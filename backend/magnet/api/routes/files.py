"""One file: what Magnet knows about it, opening it, and correcting its project.

A request names a file only by its public id; the path comes from the database (spec §10).
"""

from __future__ import annotations

from collections.abc import Callable

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, Response
from sqlalchemy import select
from starlette.exceptions import HTTPException

from magnet.api.routes import texts
from magnet.api.routes.inbox import said
from magnet.api.web import Form, Web
from magnet.core.errors import MagnetError
from magnet.database.models import FileRow, ReviewVia
from magnet.engine import inbox
from magnet.files import preview


def router(web: Web) -> APIRouter:
    r = APIRouter()
    services = web.services

    @r.get("/files/{public_id}")
    def page(request: Request, public_id: str) -> HTMLResponse:
        with services.read() as session:
            try:
                item = inbox.items(session, [inbox.file_id(session, public_id)])[0]
            except MagnetError as exc:
                raise HTTPException(404) from exc
            text = texts.of_file(services, session, public_id)
        return web.page(request, "file.html", item=item, text=text)

    @r.get("/files/{public_id}/content")
    def show(public_id: str) -> Response:
        """The file itself, for a picture or a frame in one of our pages."""
        with services.read() as session:
            path = session.scalar(
                select(FileRow.current_path).where(FileRow.public_id == public_id)
            )
        try:
            if path is None:
                raise MagnetError("no such file")
            data, kind = preview.content(path)
        except MagnetError as exc:
            text = str(exc)
            return PlainTextResponse(f"{text[:1].upper()}{text[1:]}.", 404)
        return Response(data, media_type=kind)

    @r.post("/files/{public_id}/answer")
    def answer(request: Request, public_id: str) -> Response:
        form = Form(request)
        choice = form.text("project") if form.text("answer") == "chosen" else form.text("answer")

        def work() -> str:
            now = services.clock.now_ms()
            done = services.write(
                lambda s: inbox.answer(s, [public_id], choice, ReviewVia.SEARCH, now)
            )
            return said(done, choice)

        return web.attempt(request, f"/files/{public_id}", work)

    def opens(request: Request, public_id: str, act: Callable[[str], None]) -> Response:
        def work() -> str:
            with services.read() as session:
                path = session.scalar(
                    select(FileRow.current_path).where(FileRow.public_id == public_id)
                )
            if path is None:
                raise MagnetError("no such file")
            act(path)
            return ""

        return web.attempt(request, f"/files/{public_id}", work)

    @r.post("/files/{public_id}/open")
    def open_file(request: Request, public_id: str) -> Response:
        return opens(request, public_id, services.shell.open_file)

    @r.post("/files/{public_id}/folder")
    def open_folder(request: Request, public_id: str) -> Response:
        return opens(request, public_id, services.shell.show_in_folder)

    return r
