"""The inbox (spec §8.1): files Magnet was not sure about, answered with one key each."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from magnet.api.web import Form, Web
from magnet.core.errors import MagnetError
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
        return web.page(request, "inbox.html", inbox=found, projects=projects, gone=gone)

    @r.get("/inbox/again/{at}")
    def again(request: Request, at: int) -> Response:
        with services.read() as session:
            group = inbox.answered_at(session, at)
        if group is None:
            return web.done(request, "/inbox")
        return web.page(request, "again.html", group=group)

    @r.post("/inbox/answer")
    def answer(request: Request) -> Response:
        form = Form(request)
        back = _here(form.has("gone"))
        choice = form.text("project") if form.text("answer") == "chosen" else form.text("answer")

        now = services.clock.now_ms()
        # A selected group is one box that holds the names of all its files.
        files = [one for box in form.all("file") for one in box.split()]
        try:
            done = services.write(lambda s: inbox.answer(s, files, choice, ReviewVia.INBOX, now))
        except MagnetError as exc:
            return web.problem(request, back, exc)
        return web.done(request, back, said(done, choice), again=f"/inbox/again/{done.at}")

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
