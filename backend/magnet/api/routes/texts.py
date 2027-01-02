"""Text inside files (M7.8, D73): which folders it is read in, and what was read in one file.

Every change is saved first, then the engine removes at once what may not be kept (P6).
"""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import APIRouter, Request
from fastapi.responses import Response
from sqlalchemy import exists, select
from sqlalchemy.orm import Session

from magnet.api.services import Services
from magnet.api.web import Form, Web
from magnet.core.errors import MagnetError
from magnet.database.models import FileRow, FileStatus
from magnet.database.repositories.exclusions import load_exclusion_set
from magnet.database.repositories.files import path_key
from magnet.files.identity import real_path
from magnet.privacy.redaction import PrivacyFilter
from magnet.projects.folders import existing_folder, watched
from magnet.text import finding, permission
from magnet.text.documents import Problem
from magnet.text.store import FILE_NAME

WHY = {
    Problem.ENCRYPTED: "it needs a password",
    Problem.DAMAGED: "it is damaged",
    Problem.OTHER_KIND: "it is not what its name says",
    Problem.TOO_LARGE: "it is too large",
    Problem.TOO_SLOW: "it takes too long",
    Problem.TOO_MUCH: "it needs too much memory",
}


@dataclass(frozen=True, slots=True)
class Folder:
    path: str
    on: bool  # False: left out of a folder that is on
    known: bool  # Magnet knows files in it
    count: int | None  # that have text; None: it cannot be counted now


@dataclass(frozen=True, slots=True)
class Overview:
    folders: list[Folder]
    offered: list[str]
    count: int
    size: int
    busy: bool
    waiting: int
    not_working: bool
    left_out: int

    @property
    def on(self) -> bool:
        return any(f.on for f in self.folders)


def _inside(path: str) -> str:
    return path_key(path.rstrip("\\/")) + "\\"


def _knows_files(session: Session, folder: str) -> bool:
    key = _inside(folder)
    here = (FileRow.path_key >= key, FileRow.path_key < key[:-1] + "]")  # "]" follows "\\"
    return bool(session.scalar(select(exists().where(FileRow.status == FileStatus.PRESENT, *here))))


def overview(services: Services, session: Session) -> Overview:
    """For the settings page (P10)."""
    chosen = permission.folders(session)
    places: list[str] | None
    try:
        places, size = finding.overview(services.settings.data_dir / FILE_NAME)
    except finding.TextBusy:
        places, size = None, 0
    keys = None if places is None else [path_key(p) for p in places]

    def count(folder: str) -> int | None:
        if keys is None:
            return None
        inside = _inside(real_path(folder) or folder)  # the texts have the real places
        return sum(k.startswith(inside) for k in keys)

    listed = [
        Folder(f.path, f.on, _knows_files(session, f.path), count(f.path) if f.on else None)
        for f in chosen
    ]
    stats = services.controls.text_stats()
    on = any(f.on for f in listed)
    return Overview(
        folders=listed,
        offered=watched(services.settings),
        count=len(places or ()),
        size=size,
        busy=places is None,
        waiting=stats.waiting if stats is not None and on else 0,
        not_working=stats is not None and stats.not_working,
        left_out=len(permission.files_left_out(session)),
    )


@dataclass(frozen=True, slots=True)
class OfFile:
    shown: bool = False  # there is something to say about its text
    left_out: bool = False
    busy: bool = False
    stored: finding.Stored | None = None
    why: str = ""


def of_file(services: Services, session: Session, public_id: str) -> OfFile:
    """For the page of a file (P10)."""
    if public_id in permission.files_left_out(session):
        return OfFile(shown=True, left_out=True)
    row = session.execute(
        select(FileRow.id, FileRow.current_path, FileRow.size, FileRow.fs_modified_at).where(
            FileRow.public_id == public_id
        )
    ).one()
    access = permission.TextAccess(
        PrivacyFilter(load_exclusion_set(session)), services.pause, permission.folders(session)
    )
    if not access.allowed(row.current_path):
        return OfFile()
    facts = finding.FileFacts(public_id, row.size, row.fs_modified_at)
    try:
        stored = finding.stored(services.settings.data_dir / FILE_NAME, row.id, facts)
    except finding.TextBusy:
        return OfFile(shown=True, busy=True)
    why = ""
    if stored is not None and stored.why:
        why = WHY.get(Problem(stored.why), "it did not work; Magnet may try again later")
    return OfFile(shown=True, stored=stored, why=why)


def router(web: Web) -> APIRouter:
    r = APIRouter()
    services = web.services

    @r.post("/settings/text")
    def folders(request: Request) -> Response:
        form = Form(request)

        def turn_on(text: str) -> str:
            path = services.write(lambda s: permission.turn_on(s, text))
            services.controls.text_changed()
            return f"Magnet reads the text in {path}. It starts within a minute or two."

        def work() -> str:
            if form.has("delete"):
                services.controls.forget_text()
                return "All text is deleted, and Magnet reads no more text."
            if form.has("on"):
                return turn_on(form.text("on"))
            if form.has("off"):
                path = services.write(lambda s: permission.turn_off(s, form.text("off")))
                services.controls.text_changed()
                return (
                    f"Magnet reads no text in {path} any more. What it had read there is deleted."
                )
            if form.text("do") == "out":
                # A typing mistake must not look like a folder that is left out.
                wanted = existing_folder(form.text("folder"))
                path = services.write(lambda s: permission.turn_off(s, wanted))
                services.controls.text_changed()
                return f"{path} is left out. What Magnet had read there is deleted."
            return turn_on(form.text("folder"))

        return web.attempt(request, "/settings#text", work)

    @r.post("/files/{public_id}/text")
    def one_file(request: Request, public_id: str) -> Response:
        def work() -> str:
            answer = Form(request).text("read")
            if answer not in ("yes", "never"):
                raise MagnetError("read it, or never?")

            def save(session: Session) -> None:
                known = select(exists().where(FileRow.public_id == public_id))
                if not session.scalar(known):
                    raise MagnetError("no such file")
                permission.leave_out(session, public_id, answer == "never")

            services.write(save)
            services.controls.text_changed(public_id)
            if answer == "never":
                return "Magnet never reads this file. Text it had read is deleted."
            return "Magnet may read this file again, if its folder is on."

        return web.attempt(request, f"/files/{public_id}", work)

    return r
