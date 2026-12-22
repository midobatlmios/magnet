"""The first page (spec §8.2): is Magnet recording, what waits, what happened last."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from magnet.api.web import Form, Web
from magnet.core.errors import MagnetError
from magnet.engine.overview import overview
from magnet.engine.status_report import build_report

HOUR_MS = 60 * 60_000


def router(web: Web) -> APIRouter:
    r = APIRouter()
    services = web.services

    @r.get("/")
    def dashboard(request: Request) -> HTMLResponse:
        report = build_report(services.settings, services.clock)
        with services.read() as session:
            numbers = overview(session, services.clock.now_ms())
        return web.page(
            request,
            "dashboard.html",
            report=report,
            overview=numbers,
            stopped=[c for c in report.checks if c.level == "error"],
            warnings=[c for c in report.checks if c.level == "warn"],
        )

    @r.post("/pause")
    def pause(request: Request) -> Response:
        def work() -> str:
            minutes = Form(request).text("minutes")
            if minutes and not (minutes.isdecimal() and 0 < int(minutes) <= 7 * 24 * 60):
                raise MagnetError("pause for how long?")
            services.pause.pause(int(minutes) * 60_000 if minutes else None)
            return "Paused: nothing is recorded now."

        return web.attempt(request, "/", work)

    @r.post("/resume")
    def resume(request: Request) -> Response:
        def work() -> str:
            services.pause.resume()
            return "Magnet records again."

        return web.attempt(request, "/", work)

    return r
