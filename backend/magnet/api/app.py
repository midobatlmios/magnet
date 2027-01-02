"""The local web page of Magnet (spec §8; roadmap M5): all its addresses, behind ``Guard``."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException

from magnet.api.routes import accuracy, files, home, inbox, projects, search, settings, texts
from magnet.api.security import Guard, Keys
from magnet.api.services import Services
from magnet.api.web import HERE, Web
from magnet.engine.inbox import waiting as count_waiting


def create_app(services: Services, keys: Keys, port: int) -> Guard:
    # No generated documentation pages: they load scripts from the internet.
    app = FastAPI(title="Magnet", openapi_url=None, docs_url=None, redoc_url=None)
    web = Web(services, keys)

    def menu() -> dict[str, Any]:
        with services.read() as session:
            waiting = count_waiting(session)
        return {"waiting": waiting, "paused": services.pause.status().paused}

    web.shared.append(menu)
    for part in (home, inbox, files, search, projects, accuracy, settings, texts):
        app.include_router(part.router(web))
    app.mount("/static", StaticFiles(directory=HERE / "static"))

    @app.exception_handler(HTTPException)
    def not_found(request: Request, exc: HTTPException) -> HTMLResponse:
        return web.page(request, "error.html", exc.status_code, status_code=exc.status_code)

    return Guard(app, keys, port)
