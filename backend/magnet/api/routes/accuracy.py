"""The accuracy page (spec §8.5): the numbers of ``scripts/evaluate.py --live``, and a
random sample of automatic decisions to check, which keeps them honest."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from magnet.api.routes.inbox import said
from magnet.api.web import Form, Web
from magnet.database.models import ReviewVia
from magnet.engine import inbox
from magnet.evaluation import metrics
from magnet.evaluation.live import measure, sample
from magnet.projects import folders

BREAKDOWN = (
    ("project", "By project"),
    ("file_type", "By type of file"),
    ("family", "By kind of evidence"),
    ("origin", "By where the file came from"),
)
WORDS = {
    ("family", "origin"): "its origin or folder",
    ("family", "direct"): "the window in front",
    ("family", "session"): "recent activity",
    ("family", "learned"): "your earlier answers",
    ("family", "focus"): "the focus set in the tray",
    ("origin", "zone_identifier"): "a download",
    ("origin", "browser_history"): "a download",
    ("origin", "recent_items"): "a file opened before",
    ("origin", "screenshot"): "a screenshot",
    ("origin", "none"): "not known",
}
TARGETS = {
    "precision": f"{metrics.TARGET_PRECISION:.0%} or more",
    "recall": f"{metrics.TARGET_INBOX_RECALL:.0%} or more",
    "per_day": f"{metrics.TARGET_INBOX_PER_DAY} or fewer",
    "lower_bound": f"{metrics.TARGET_LOWER_BOUND:.0%}",
    "reviewed": metrics.TARGET_REVIEWED,
}


def router(web: Web) -> APIRouter:
    r = APIRouter()
    services = web.services

    @r.get("/accuracy")
    def page(request: Request) -> HTMLResponse:
        with services.read() as session:
            live = measure(session, folders.watched(services.settings))
        m = live.metrics
        parts = [("By score", [(k, v) for k, v in m.calibration.items() if v.total])]
        for dimension, title in BREAKDOWN:
            found = sorted(m.by.get(dimension, {}).items(), key=lambda kv: -kv[1].total)
            parts.append((title, [(_name(dimension, k, live.names), v) for k, v in found]))
        return web.page(
            request, "accuracy.html", live=live, m=m, parts=parts, targets=TARGETS,
            wrong=[(j.file, live.paths[j.file], live.names[j.decision.project_id or 0],
                    None if j.project_id is None else live.names[j.project_id])
                   for j in reversed(m.wrong)],
        )  # fmt: skip

    @r.get("/accuracy/sample")
    def picked(request: Request) -> Response:
        start = request.query_params.get("from", "")
        inside = "inside" in request.query_params
        now = services.clock.now_ms()
        if not (start.isdecimal() and int(start) <= now):
            return RedirectResponse(_sample(now, inside), 303)
        with services.read() as session:
            found = sample(session, int(start), inside=inside)
            items = inbox.items(session, list(found.left))
        return web.page(
            request, "sample.html", items=items, size=found.size, inside=inside,
            here=_sample(int(start), inside), again=_sample(now, inside),
        )  # fmt: skip

    @r.post("/accuracy/sample")
    def answer(request: Request) -> Response:
        form = Form(request)
        choice = form.text("project") if form.text("answer") == "chosen" else form.text("answer")
        start = request.query_params.get("from", "")
        back = _sample(int(start) if start.isdecimal() else 0, "inside" in request.query_params)

        def work() -> str:
            now = services.clock.now_ms()
            file = form.text("file")
            done = services.write(lambda s: inbox.answer(s, [file], choice, ReviewVia.SAMPLE, now))
            return said(done, choice)

        return web.attempt(request, back, work)

    return r


def _sample(start: int, inside: bool) -> str:
    return f"/accuracy/sample?from={start}{'&inside' if inside else ''}"


def _name(dimension: str, key: str, projects: dict[int, str]) -> str:
    if dimension == "project":
        return projects[int(key)]
    return WORDS.get((dimension, key), key)
