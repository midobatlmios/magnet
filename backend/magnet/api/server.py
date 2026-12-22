"""Runs the web page in a thread of the engine (architecture D6, D45).

Only on 127.0.0.1: other computers cannot reach it. If the port is taken, any free one is
used, and the tray and ``magnet open`` are told which.
"""

from __future__ import annotations

import asyncio
import contextlib
import socket
import threading
import time

import uvicorn

from magnet.api.app import create_app
from magnet.api.security import Keys, load_secret
from magnet.api.services import Services
from magnet.core.errors import MagnetError
from magnet.core.logging import get_logger

log = get_logger(__name__)

ADDRESS = "127.0.0.1"
START_TIMEOUT_S = 10.0


def _listen(port: int) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
    if exclusive is not None:  # Windows: no other program may take the same port as well
        sock.setsockopt(socket.SOL_SOCKET, exclusive, 1)
    try:
        sock.bind((ADDRESS, port))
    except OSError:
        sock.close()
        raise
    return sock


class _QuietServer(uvicorn.Server):
    """uvicorn wakes up ten times a second to see whether it should stop, which costs half
    as much as recording does. This one sleeps until it is told."""

    _told: asyncio.Event
    _loop: asyncio.AbstractEventLoop | None = None

    async def main_loop(self) -> None:
        self._told = asyncio.Event()
        self._loop = asyncio.get_running_loop()
        if not self.should_exit:
            await self._told.wait()

    def leave(self) -> None:
        """From any thread."""
        self.should_exit = True
        if self._loop is not None:
            with contextlib.suppress(RuntimeError):  # it has already ended
                self._loop.call_soon_threadsafe(self._told.set)


class WebServer:
    def __init__(self, services: Services, port: int | None = None) -> None:
        self._services = services
        self._keys = Keys(load_secret(services.settings.data_dir), services.clock)
        wanted = services.settings.web_port if port is None else port
        try:
            self._socket = _listen(wanted)
        except OSError:
            self._socket = _listen(0)
        self.port = int(self._socket.getsockname()[1])
        if self.port != wanted:
            log.warning("web port taken, another one is used", extra={"port": self.port})
        config = uvicorn.Config(
            create_app(services, self._keys, self.port),
            loop="asyncio",
            http="h11",
            ws="none",
            lifespan="off",
            log_config=None,
            log_level="critical",
            access_log=False,  # addresses contain what was searched
            proxy_headers=False,
            server_header=False,
            date_header=False,  # the quiet server does not keep it up to date
            timeout_graceful_shutdown=2,
        )
        self._server = _QuietServer(config)
        self._thread = threading.Thread(target=self._run, name="magnet-web", daemon=True)

    @property
    def is_alive(self) -> bool:
        return self._thread.is_alive()

    def link(self) -> str:
        """Opens Magnet in a browser; works once, for a minute."""
        return link(self.port, self._keys)

    def _run(self) -> None:
        self._server.run(sockets=[self._socket])

    def start(self) -> WebServer:
        self._thread.start()
        deadline = time.monotonic() + START_TIMEOUT_S
        while not self._server.started:
            if not self.is_alive or time.monotonic() > deadline:
                self.stop()
                raise MagnetError("the web page did not start")
            time.sleep(0.02)
        return self

    def stop(self) -> None:
        self._server.leave()
        if self._thread.ident is not None:
            self._thread.join(5.0)
        with contextlib.suppress(OSError):
            self._socket.close()
        self._services.close()


def link(port: int, keys: Keys) -> str:
    return f"http://{ADDRESS}:{port}/open?token={keys.new_link_token()}"
