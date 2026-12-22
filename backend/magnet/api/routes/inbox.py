"""The inbox (spec §8.1): files Magnet was not sure about, answered with one key each."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from magnet.api.web import Form, Web
from magnet.database.models import ReviewVia
from magnet.engine import inbox

ANSWERED = {
    inbox.NO_PROJECT: "{} belongs to no project.",
    inbox.SKIP: "{} is left out.",
}
ANSWERED_MANY = {
    inbox.NO_PROJECT: "{} belong to no project.",
    inbox.SKIP: "{} are left out.",
}


def said(done: inbox.Answered, answer: str) -> str:
    what = done.name if done.files == 1 else f"{done.files} files"
    if done.project is not None:
        return f"{what} {'belongs' if done.files == 1 else 'belong'} to {done.project}."
    return (ANSWERED if done.files == 1 else ANSWERED_MANY)[answer].format(what)


def router(web: Web) -> APIRouter:
    r = APIRouter()
    services = web.services

    @r.get("/inbox")
    def page(request: Request) -> HTMLResponse:
        gone = "gone" in request.query_params
        with services.read() as session:
            found = inbox.inbox(session, gone=gone)
            projects = inbox.projects(session)
        return web.page(
            request, "inbox.html", inbox=found, projects=projects, gone=gone, here=_here(gone)
        )

    @r.post("/inbox/answer")
    def answer(request: Request) -> Response:
        form = Form(request)
        back = _here(form.has("gone"))
        choice = form.text("project") if form.text("answer") == "chosen" else form.text("answer")

        def work() -> str:
            now = services.clock.now_ms()
            files = form.all("file")
            done = services.write(lambda s: inbox.answer(s, files, choice, ReviewVia.INBOX, now))
            return said(done, choice)

        return web.attempt(request, back, work)

    @r.post("/inbox/leave-out-folder")
    def leave_out_folder(request: Request) -> Response:
        form = Form(request)
        gone = form.has("gone")

        def work() -> str:
            now = services.clock.now_ms()
            done = services.write(
                lambda s: inbox.leave_out_folder(s, form.text("like"), now, gone=gone)
            )
            return said(done, inbox.SKIP)

        return web.attempt(request, _here(gone), work)

    return r


def _here(gone: bool) -> str:
    return "/inbox?gone" if gone else "/inbox"
