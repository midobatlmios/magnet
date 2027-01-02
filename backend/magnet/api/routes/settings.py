"""The settings page (spec §8.6). Every change works at once, without a restart.

Settings are in ``settings.toml`` (D48); exclusions, search folders and what was learned
are in the database.
"""

from __future__ import annotations

from collections.abc import Callable

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from magnet.api.routes import texts
from magnet.api.web import Form, Web
from magnet.attribution import LearnedKind
from magnet.attribution.families import learned_strength
from magnet.attribution.learning import learn
from magnet.collectors.known_folders import DEFAULT_KNOWN_FOLDERS, is_within
from magnet.core.config import Settings, settings_file
from magnet.core.errors import MagnetError
from magnet.database import backups
from magnet.database.models import ExclusionKind
from magnet.engine import learned
from magnet.evaluation import snapshots
from magnet.privacy import rules
from magnet.projects import folders, roots
from magnet.projects.merge import merged
from magnet.search.query import project_names

KNOWN = {
    "desktop": "Desktop",
    "downloads": "Downloads",
    "pictures": "Pictures",
    "screenshots": "Screenshots",
}
KINDS = {
    ExclusionKind.PROCESS: ("App", "outlook.exe"),
    ExclusionKind.TITLE_REGEX: ("Window title", "salary"),
    ExclusionKind.PATH: ("Folder", r"C:\Users\me\Private"),
    ExclusionKind.EXTENSION: ("File type", ".kdbx"),
}
THRESHOLDS = ("auto_min_score", "auto_min_margin", "unsure_min_score")
LEARNED_SHOWN = 100
BLOCKED = "it is turned off in Windows: turn it on in Settings, Apps, Startup"


def router(web: Web) -> APIRouter:
    r = APIRouter()
    services = web.services

    def standard(name: str) -> object:
        return Settings.model_fields[name].default

    @r.get("/settings")
    def page(request: Request) -> HTMLResponse:
        s = services.settings
        with services.read() as session:
            facts = learned.load_facts(session)
            found = learn(facts, services.clock.now_ms() + 1).associations
            names = project_names(session, merged(session))
            apps = rules.seen_apps(session)
            look_in, ignored = roots.roots(session), roots.ignored(session)
            excluded = rules.rules(session)
            text = texts.overview(services, session)
        shown = [
            (a, names.get(a.project_id, ""), learned_strength(a.agree, a.disagree)) for a in found
        ]
        return web.page(
            request, "settings.html", settings=s, known=KNOWN, kinds=KINDS, apps=apps,
            private_apps=[(a, rules.MAIL_AND_CHAT[a]) for a in apps if a in rules.MAIL_AND_CHAT],
            learned=sorted(shown, key=lambda x: (-x[2], x[0].value))[:LEARNED_SHOWN],
            learned_total=len(shown), standard=standard, file=settings_file(),
            copies=len(snapshots.snapshots(snapshots.FOLDER)),
            backups=backups.backups(backups.backup_dir(s.data_dir)),
            roots=look_in, ignored=ignored, rules=excluded, autostart=services.shell.autostart(),
            text=text,
        )  # fmt: skip

    def change(request: Request, section: str, work: Callable[[Form], str]) -> Response:
        form = Form(request)
        return web.attempt(request, f"/settings#{section}", lambda: work(form))

    # -------------------------------------------------------------- start

    @r.post("/settings/start")
    def start(request: Request) -> Response:
        def work(form: Form) -> str:
            wanted = form.text("autostart")
            if wanted not in ("on", "off"):
                raise MagnetError("on or off?")
            found = services.shell.set_autostart(wanted == "on")
            if found == "blocked":
                raise MagnetError(BLOCKED)
            if found == "on":
                return "Magnet starts when you sign in to Windows."
            return "Magnet does not start by itself any more. It runs until you exit it."

        return change(request, "start", work)

    # -------------------------------------------------------------- folders

    @r.post("/settings/folders")
    def watched(request: Request) -> Response:
        def work(form: Form) -> str:
            extra = [str(p) for p in services.settings.extra_watched_folders]
            if form.has("add"):
                path = _to_watch(form.text("add"), services.settings)
                services.change_settings(extra_watched_folders=[*extra, path])
                return f"{path} is watched. What lies there already is known, not new."
            if form.has("remove"):
                left = [p for p in extra if p.casefold() != form.text("remove").casefold()]
                if len(left) == len(extra):
                    raise MagnetError("this folder is not watched")
                services.change_settings(extra_watched_folders=left)
                return f"{form.text('remove')} is not watched any more. Its files stay known."
            chosen = [name for name in DEFAULT_KNOWN_FOLDERS if name in form.all("known")]
            if not chosen and not extra:
                raise MagnetError("without a folder Magnet sees no files; keep at least one")
            services.change_settings(watched_known_folders=[str(name) for name in chosen])
            return "The watched folders are changed."

        return change(request, "folders", work)

    @r.post("/settings/roots")
    def search_folders(request: Request) -> Response:
        def work(form: Form) -> str:
            now = services.clock.now_ms()
            if form.has("add"):
                path, depth = folders.existing_folder(form.text("add")), form.text("depth") or "3"
                if not (depth.isdecimal() and 1 <= int(depth) <= 6):
                    raise MagnetError("how many levels deep? 1 to 6")
                services.write(lambda s: roots.add_root(s, path, int(depth), now))
                return f"Projects are looked for in {path}."
            if form.has("remove"):
                services.write(lambda s: roots.remove_root(s, form.text("remove")))
                return f"Projects are not looked for in {form.text('remove')} any more."
            services.write(lambda s: roots.set_ignored(s, form.text("propose"), False))
            return f"{form.text('propose')} can be proposed as a project again."

        return change(request, "roots", work)

    # -------------------------------------------------------------- what is recorded

    @r.post("/settings/exclusions")
    def exclusions(request: Request) -> Response:
        def work(form: Form) -> str:
            now = services.clock.now_ms()
            if form.has("pattern"):
                kind, text = form.text("kind"), form.text("pattern")
                what = services.write(lambda s: rules.add(s, kind, text, now))
            elif form.has("remove"):
                rule = _number(form.text("remove"))
                what = services.write(lambda s: rules.remove(s, rule, now))
            else:
                rule = _number(form.text("on") or form.text("off"))
                what = services.write(lambda s: rules.turn(s, rule, form.has("on"), now))
            services.controls.exclusions_changed()
            stopped = form.has("pattern") or form.has("on")
            return f"{what} is {'not recorded' if stopped else 'recorded again'} from now on."

        return change(request, "exclusions", work)

    @r.post("/settings/titles")
    def titles(request: Request) -> Response:
        def work(form: Form) -> str:
            days = _number(form.text("days"))
            if not 1 <= days <= 3650:
                raise MagnetError("between 1 and 3650 days")
            services.change_settings(title_retention_days=days)
            return f"Window titles are deleted after {days} {'day' if days == 1 else 'days'}."

        return change(request, "titles", work)

    @r.post("/settings/delete")
    def delete(request: Request) -> Response:
        def work(form: Form) -> str:
            what = form.text("what")
            if what not in ("activity", "everything") or not form.has("sure"):
                raise MagnetError("nothing was deleted: tick the box to confirm")
            services.controls.forget(everything=what == "everything")
            if what == "everything":
                return "Everything Magnet recorded is deleted. It starts again from now."
            return "The activity history is deleted. Files keep their projects."

        return change(request, "delete", work)

    # -------------------------------------------------------------- decisions

    @r.post("/settings/learned")
    def forget(request: Request) -> Response:
        def work(form: Form) -> str:
            kind, _, value = form.text("forget").partition(":")
            if kind not in {k.value for k in LearnedKind} or not value:
                raise MagnetError("what should be forgotten?")
            now = services.clock.now_ms()
            services.write(lambda s: learned.forget(s, LearnedKind(kind), value, now))
            return f"\u201c{value}\u201d is forgotten. Later answers can teach it again."

        return change(request, "learned", work)

    @r.post("/settings/thresholds")
    def thresholds(request: Request) -> Response:
        def work(form: Form) -> str:
            if form.has("standard"):
                services.change_settings(**dict.fromkeys(THRESHOLDS))
                return "The standard values count again for new files."
            values = {name: _share(form.text(name)) for name in THRESHOLDS}
            if values["unsure_min_score"] > values["auto_min_score"]:
                raise MagnetError("a guess cannot need a higher score than an automatic decision")
            services.change_settings(**values)
            return "Saved. The new values count for new files."

        return change(request, "thresholds", work)

    return r


def _number(text: str) -> int:
    if not text.isdecimal():
        raise MagnetError("a whole number is needed")
    return int(text)


def _share(text: str) -> float:
    try:
        value = float(text.replace(",", "."))
    except ValueError:
        value = -1.0
    if not 0.0 <= value <= 1.0:
        raise MagnetError("the values go from 0 to 1, for example 0.6")
    return round(value, 3)


def _to_watch(text: str, settings: Settings) -> str:
    path = folders.existing_folder(text)
    if is_within(settings.data_dir, path) or is_within(path, settings.data_dir):
        raise MagnetError("Magnet keeps its own data there; it cannot watch itself")
    for folder in folders.watched(settings):
        if is_within(path, folder):
            raise MagnetError(f"it is watched already, with {folder}")
    return path
