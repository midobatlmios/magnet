"""What every page shares: templates, messages after an action, and reading a form."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from pathlib import Path, PureWindowsPath
from typing import Any
from urllib.parse import urlencode

from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from jinja2 import Environment, FileSystemLoader, StrictUndefined

from magnet.api.security import FORM, SESSION, Keys
from magnet.api.services import Services
from magnet.core.clock import ms_to_datetime
from magnet.core.errors import MagnetError
from magnet.evaluation.metrics import shown
from magnet.files.preview import shows
from magnet.search.parser import app_label, app_name

HERE = Path(__file__).parent


class Form:
    """The fields of a POST that ``Guard`` has checked."""

    def __init__(self, request: Request) -> None:
        self._fields: dict[str, list[str]] = request.scope[FORM]

    def all(self, name: str) -> list[str]:
        return self._fields.get(name, [])

    def text(self, name: str) -> str:
        return (self.all(name) or [""])[0].strip()

    def has(self, name: str) -> bool:
        return name in self._fields


# ------------------------------------------------------------------ how things are shown


def _local(ms: int) -> datetime:
    return ms_to_datetime(ms).astimezone()


def when(ms: int | None, now: int) -> str:
    """Short, as people say it: the time today, the day this week, else the date."""
    if ms is None:
        return "never"
    then, today = _local(ms), _local(now).date()
    days = (today - then.date()).days
    if days == 0:
        return f"today {then:%H:%M}"
    if days == 1:
        return f"yesterday {then:%H:%M}"
    if 1 < days < 7:
        return f"{then:%A %H:%M}"
    return f"{then.day} {then:%b}" + ("" if then.year == today.year else f" {then.year}")


def exact(ms: int) -> str:
    return _local(ms).strftime("%a %d %b %Y %H:%M:%S")


def day(ms: int, now: int) -> str:
    then, today = _local(ms), _local(now).date()
    said = {0: "Today", 1: "Yesterday"}.get((today - then.date()).days, f"{then:%A}")
    return f"{said}, {then.day} {then:%B}" + ("" if then.year == today.year else f" {then.year}")


def clock(ms: int) -> str:
    return f"{_local(ms):%H:%M}"


def percent(share: float | None) -> str:
    return "no data" if share is None else f"{share:.0%}"


def count(n: float) -> str:
    """12, 1,234 or 3.5 (files answered together count as one)."""
    return f"{n:,.1f}".removesuffix(".0")


def size(n: int) -> str:
    return f"{max(n, 1000) / 1e3:,.0f} KB" if n < 1e6 else f"{n / 1e6:,.1f} MB"


def app(process: str) -> str:
    """VS Code, Firefox."""
    return app_label(app_name(process))


class Web:
    def __init__(self, services: Services, keys: Keys) -> None:
        self.services = services
        self._keys = keys
        self._messages: dict[str, tuple[str, str]] = {}  # session → (kind, text), shown once
        # Seen on every page (the menu); each page adds its own.
        self.shared: list[Callable[[], dict[str, Any]]] = []
        self._templates = Environment(
            loader=FileSystemLoader(HERE / "templates"),
            autoescape=True,  # file names and window titles are text anyone can choose
            undefined=StrictUndefined,
            trim_blocks=True,
            lstrip_blocks=True,
        )
        self._templates.filters.update(
            when=lambda ms: when(ms, services.clock.now_ms()),
            day=lambda ms: day(ms, services.clock.now_ms()),
            clock=clock,
            exact=exact,
            percent=percent,
            count=count,
            size=size,
            shown=shown,
            filename=lambda path: PureWindowsPath(path).name,
            app=app,
            shows=shows,
            query=lambda text, **more: urlencode({"q": text, **more}),
        )

    def page(self, request: Request, name: str, code: int = 200, **values: Any) -> HTMLResponse:
        session = request.scope[SESSION]
        shared: dict[str, Any] = {}
        for part in self.shared:
            shared |= part()
        text = self._templates.get_template(name).render(
            **shared,
            **values,
            path=request.url.path,
            csrf=self._keys.csrf(session),
            message=self._messages.pop(session, None),
        )
        return HTMLResponse(text, code)

    def done(self, request: Request, back: str, text: str = "", **data: Any) -> Response:
        """After a change: the next page says ``text``; a script gets it as an answer."""
        if _is_script(request):
            return JSONResponse({"ok": True, "text": text, **data})
        if text:
            self._messages[request.scope[SESSION]] = ("done", text)
        return RedirectResponse(back, 303)

    def problem(self, request: Request, back: str, error: MagnetError) -> Response:
        text = str(error)
        text = text[:1].upper() + text[1:]
        if _is_script(request):
            return JSONResponse({"ok": False, "text": text}, 409)
        self._messages[request.scope[SESSION]] = ("problem", text)
        return RedirectResponse(back, 303)

    def attempt(
        self, request: Request, back: str, work: Callable[[], str], **data: Any
    ) -> Response:
        """Do ``work`` and say what it returns, or what went wrong."""
        try:
            text = work()
        except MagnetError as exc:
            return self.problem(request, back, exc)
        return self.done(request, back, text, **data)


def _is_script(request: Request) -> bool:
    return request.headers.get("accept", "").startswith("application/json")
