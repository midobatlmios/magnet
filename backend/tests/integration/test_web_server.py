"""M5.1: the web page of a running engine, over a real connection on this PC."""

from __future__ import annotations

import io
import os
import re
import socket
import subprocess
import sys
import threading
import urllib.error
import urllib.request
import webbrowser
from collections.abc import Iterator
from http.cookiejar import CookieJar
from pathlib import Path

import pytest

import magnet.app
from magnet.api import server
from magnet.api.server import WebServer
from magnet.api.services import Services
from magnet.cli import main
from magnet.core.clock import SystemClock
from magnet.core.config import Settings
from magnet.core.errors import MagnetError
from magnet.desktop import icon
from magnet.desktop.tray import Tray
from magnet.engine import health
from magnet.engine.engine import MagnetEngine
from magnet.engine.status_report import DbFacts, build_report
from magnet.projects import registry
from magnet.projects.registry import ProjectChange
from tests.fakes import FakeWindowApi
from tests.integration.test_engine import (  # noqa: F401 - fixtures
    home,
    make_engine,
    settings,
    wait_for,
    windows,
)
from tests.web import FakeShell

NO_TRAY = {"tray": False}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture
def running(
    settings: Settings,  # noqa: F811
    home: dict[str, Path],  # noqa: F811
    windows: FakeWindowApi,  # noqa: F811
) -> Iterator[Settings]:
    """``magnet run`` in a thread, on a free port."""
    here = settings.model_copy(update={"web_port": free_port()})
    stop = threading.Event()

    def make(s: Settings) -> MagnetEngine:
        return make_engine(s, home, windows)

    thread = threading.Thread(target=magnet.app.run, args=(here, stop, make), kwargs=NO_TRAY)
    thread.start()
    try:
        assert wait_for(lambda: "web" in components(here))
        yield here
    finally:
        stop.set()
        thread.join(30)
    assert not thread.is_alive()
    assert build_report(here, SystemClock()).state == "stopped"


def components(settings: Settings) -> dict[str, dict[str, object]]:  # noqa: F811
    return (health.read_status(settings.data_dir) or {}).get("components") or {}


def test_magnet_open_gives_a_link_that_opens_the_page(
    running: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = io.StringIO()
    monkeypatch.setenv("MAGNET_DATA_DIR", str(running.data_dir))
    assert main(["open", "--no-browser"], out=out) == 0
    url = re.search(r"http://\S+", out.getvalue())
    assert url is not None
    assert url.group().startswith(f"http://127.0.0.1:{running.web_port}/open?token=")

    browser = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
    with browser.open(url.group(), timeout=10) as page:
        assert page.url == f"http://127.0.0.1:{running.web_port}/"
        assert "<h1>Recording</h1>" in page.read().decode()
        assert "server" not in {k.casefold() for k in page.headers}
    with pytest.raises(urllib.error.HTTPError, match="403"):  # a second use
        browser.open(url.group(), timeout=10)


def test_only_this_pc_can_connect(running: Settings) -> None:
    others = {
        str(a[4][0]) for a in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    } - {"127.0.0.1"}
    for address in others:
        with pytest.raises(OSError):
            socket.create_connection((address, running.web_port), timeout=1).close()
    with pytest.raises(OSError), socket.socket() as other:  # nor take the port over
        other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        other.bind(("127.0.0.1", running.web_port))


@pytest.fixture
def addresses() -> Iterator[list[str]]:
    """Every address this process names in a socket call while the test runs."""
    seen: list[str] = []
    on = True

    def listen(event: str, args: tuple[object, ...]) -> None:  # stays installed, but silent
        if on and event in ("socket.bind", "socket.connect", "socket.sendto"):
            address = args[1]
            seen.append(str(address[0] if isinstance(address, tuple) else address))
        elif on and event in ("socket.getaddrinfo", "socket.gethostbyname"):
            seen.append(str(args[0]))

    sys.addaudithook(listen)
    yield seen
    on = False


def test_magnet_makes_no_network_calls(
    addresses: list[str],
    running: Settings,
    home: dict[str, Path],  # noqa: F811
) -> None:
    """Spec §10: no socket other than the page's own, on this PC only."""
    (home["downloads"] / "invoice.pdf").write_bytes(b"%PDF-1.7 test")
    assert wait_for(lambda: (build_report(running, SystemClock()).db or DbFacts()).files > 0)
    with pytest.raises(urllib.error.HTTPError, match="403"):
        urllib.request.urlopen(f"http://127.0.0.1:{running.web_port}/", timeout=10)
    assert set(addresses) == {"127.0.0.1"}


@pytest.mark.windows
def test_windows_sees_only_the_page_of_this_pc(running: Settings) -> None:
    """The same, asked of Windows: it also knows about sockets made outside Python."""
    netstat = str(Path(os.environ["SYSTEMROOT"], "System32", "netstat.exe"))
    listed = subprocess.run([netstat, "-ano"], capture_output=True, check=True, timeout=30)
    rows = [line.split() for line in listed.stdout.decode(errors="replace").splitlines()]
    mine = [row for row in rows if row and row[-1] == str(os.getpid())]
    assert {row[1].rpartition(":")[0] for row in mine} == {"127.0.0.1"}
    listening = [row[1] for row in mine if row[2].endswith(":0")]
    assert listening == [f"127.0.0.1:{running.web_port}"]


def test_a_taken_port_is_replaced(settings: Settings, migrated_db: Path) -> None:  # noqa: F811
    here = settings.model_copy(update={"data_dir": migrated_db.parent})
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        port = taken.getsockname()[1]
        services = Services(here, SystemClock(), None, FakeShell())  # type: ignore[arg-type]
        web = WebServer(services, port).start()
        try:
            assert web.port != port
            assert f":{web.port}/open?token=" in web.link()
            with urllib.request.urlopen(f"http://127.0.0.1:{web.port}/health", timeout=5) as r:
                assert r.read() == b"ok"
        finally:
            web.stop()
        assert not web.is_alive


def test_recording_goes_on_without_the_web_page(
    settings: Settings,  # noqa: F811
    home: dict[str, Path],  # noqa: F811
    windows: FakeWindowApi,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(*_: object) -> None:
        raise RuntimeError("no page today")

    monkeypatch.setattr(server, "WebServer", broken)
    stop, seen = threading.Event(), []

    def make(s: Settings) -> MagnetEngine:
        engine = make_engine(s, home, windows)
        seen.append(engine)
        return engine

    thread = threading.Thread(target=magnet.app.run, args=(settings, stop, make), kwargs=NO_TRAY)
    thread.start()
    try:
        assert wait_for(lambda: "web" in components(settings))
        report = build_report(settings, SystemClock())
        assert report.state == "running"
        web = next(c for c in report.checks if c.name == "web page")
        assert (web.level, web.detail) == ("error", "STOPPED | RuntimeError")
        out = io.StringIO()
        monkeypatch.setenv("MAGNET_DATA_DIR", str(settings.data_dir))
        assert main(["open"], out=out) != 0
    finally:
        stop.set()
        thread.join(30)
    assert build_report(settings, SystemClock()).state == "stopped"


class FakeTrayIcon:
    def __init__(self, controls: Tray) -> None:
        self.controls = controls
        self.stopped = False

    def start(self) -> FakeTrayIcon:
        return self

    def stop(self) -> None:
        self.stopped = True

    def health(self) -> dict[str, object]:
        return {"alive": True, "shown": True, "errors": 0, "last_error": None}


def test_the_tray_works_with_the_running_engine(
    settings: Settings,  # noqa: F811
    home: dict[str, Path],  # noqa: F811
    windows: FakeWindowApi,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    here = settings.model_copy(update={"web_port": free_port()})
    trays: list[FakeTrayIcon] = []
    opened: list[str] = []

    def tray_icon(controls: Tray) -> FakeTrayIcon:
        trays.append(FakeTrayIcon(controls))
        return trays[0]

    def browser(url: str) -> bool:
        opened.append(url)
        return len(opened) == 1

    monkeypatch.setattr(icon, "TrayIcon", tray_icon)
    monkeypatch.setattr(webbrowser, "open", browser)
    engines: list[MagnetEngine] = []

    def make(s: Settings) -> MagnetEngine:
        engines.append(make_engine(s, home, windows))
        return engines[0]

    stop = threading.Event()
    thread = threading.Thread(target=magnet.app.run, args=(here, stop, make))
    thread.start()
    try:
        assert wait_for(lambda: "tray" in components(here))
        check = next(c for c in build_report(here, SystemClock()).checks if c.name == "tray icon")
        assert (check.level, check.detail) == ("ok", "shown")
        controls = trays[0].controls
        assert controls.state(fresh=True).lines == ("Recording",)
        project = engines[0].write(lambda s: registry.add(s, ProjectChange(name="Atlas"), 1))
        controls.focus(project)
        assert controls.state().focus == icon.Choice(project, "Atlas")

        controls.open_page()
        assert opened[0].startswith(f"http://127.0.0.1:{here.web_port}/open?token=")
        with pytest.raises(MagnetError, match="could not open a browser"):
            controls.open_page()

        controls.leave()  # "Exit"
        thread.join(30)
        assert not thread.is_alive()
    finally:
        stop.set()
        thread.join(30)
    assert trays[0].stopped
    assert build_report(here, SystemClock()).state == "stopped"


def test_recording_goes_on_without_the_tray(
    settings: Settings,  # noqa: F811
    home: dict[str, Path],  # noqa: F811
    windows: FakeWindowApi,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(*_: object) -> None:
        raise RuntimeError("no taskbar today")

    monkeypatch.setattr(icon, "TrayIcon", broken)
    here = settings.model_copy(update={"web_port": free_port()})
    stop = threading.Event()

    def make(s: Settings) -> MagnetEngine:
        return make_engine(s, home, windows)

    thread = threading.Thread(target=magnet.app.run, args=(here, stop, make))
    thread.start()
    try:
        assert wait_for(lambda: "tray" in components(here))
        report = build_report(here, SystemClock())
        assert report.state == "running"
        checks = {c.name: (c.level, c.detail) for c in report.checks}
        assert checks["tray icon"] == ("error", "STOPPED | RuntimeError")
        assert checks["web page"][0] == "ok"
    finally:
        stop.set()
        thread.join(30)
    assert not thread.is_alive()


def test_no_link_when_magnet_does_not_run() -> None:
    assert main(["open"], out=io.StringIO()) != 0
