"""``magnet run``: the engine, with the web page and the tray beside it (D6, D45, D50).

Recording comes first: if one of these parts cannot start, the engine goes on without it,
and ``magnet status`` says so.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from magnet.api.services import Services
from magnet.core.config import Settings
from magnet.core.errors import MagnetError
from magnet.core.logging import get_logger
from magnet.desktop.shell import WindowsShell
from magnet.engine.engine import MagnetEngine

if TYPE_CHECKING:
    from magnet.api.server import WebServer

log = get_logger(__name__)

Health = Callable[[], dict[str, Any]]


@dataclass
class _App:
    """The running engine and what the parts beside it share."""

    engine: MagnetEngine
    services: Services
    leave: Callable[[], None]  # stops Magnet
    server: WebServer | None = None
    closing: list[Callable[[], object]] = field(default_factory=list)


def run(
    settings: Settings,
    stop: threading.Event,
    make_engine: Callable[[Settings], MagnetEngine] = MagnetEngine,
    *,
    tray: bool = True,
) -> None:
    """Start everything, wait for ``stop`` (or Ctrl+C), and stop it in reverse."""
    engine = make_engine(settings).start()
    services = Services(engine.settings, engine.clock, engine, WindowsShell())
    app = _App(engine, services, stop.set)
    app.closing.append(services.close)
    try:
        _companion(app, "web", _web)
        if tray:
            _companion(app, "tray", _tray)
        while not stop.wait(1.0):
            pass
    except KeyboardInterrupt:
        log.info("interrupted")
    finally:
        for close in reversed(app.closing):
            try:
                close()
            except Exception:
                log.exception("could not stop a part of Magnet")
        engine.stop()


def _companion(app: _App, name: str, start: Callable[[_App], Health]) -> None:
    """Start a part that recording does not need; its health goes to ``status.json``."""
    try:
        health = start(app)
    except Exception as exc:
        log.exception("a part of Magnet did not start", extra={"part": name})
        failure = {"alive": False, "last_error": type(exc).__name__}
        app.engine.add_companion(name, lambda: failure)
    else:
        app.engine.add_companion(name, health)


def _web(app: _App) -> Health:
    from magnet.api.server import WebServer

    server = WebServer(app.services).start()
    app.server = server
    app.closing.append(server.stop)
    return lambda: {"alive": server.is_alive, "port": server.port}


def _tray(app: _App) -> Health:
    from magnet.desktop.icon import TrayIcon
    from magnet.desktop.tray import Tray

    icon = TrayIcon(Tray(app.services, lambda: _open_page(app), app.leave)).start()
    app.closing.append(icon.stop)
    return icon.health


def _open_page(app: _App) -> None:
    import webbrowser

    if app.server is None or not app.server.is_alive:
        raise MagnetError("the web page is not running. To see why: magnet status")
    if not webbrowser.open(app.server.link()):
        raise MagnetError("Windows could not open a browser")
