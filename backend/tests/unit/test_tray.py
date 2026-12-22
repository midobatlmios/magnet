"""M5.8: the tray (spec §8.7). The real Windows icon: ``tests/windows/test_tray_real.py``."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session

import magnet.desktop.icon as icon_module
import magnet.desktop.tray as module
from magnet.api.services import Services
from magnet.core.clock import FakeClock, ms_to_datetime
from magnet.core.config import load_settings
from magnet.core.errors import MagnetError
from magnet.database.models import ProjectRow
from magnet.desktop.icon import Choice, Look, TrayIcon, TrayState, draw
from magnet.desktop.tray import Tray
from magnet.engine.status_report import Check
from magnet.projects.merge import merge
from tests.demo import DAY, HOUR, MINUTE, Demo
from tests.web import NOW, FakeControls, FakeShell


def at(ms: int, form: str = "%H:%M") -> str:
    return ms_to_datetime(ms).astimezone().strftime(form)


# ------------------------------------------------------------------ what it shows and does


@pytest.fixture
def checks(monkeypatch: pytest.MonkeyPatch) -> list[Check]:
    """The health checks of a running engine; change them to break something."""
    found = [Check("engine", "ok", "running"), Check("idle detector", "warn", "1 error")]
    monkeypatch.setattr(module, "build_report", lambda *_: SimpleNamespace(checks=found))
    return found


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(NOW)


@pytest.fixture
def tray(
    engine: Engine, migrated_db: Path, clock: FakeClock, checks: list[Check]
) -> Iterator[Tray]:
    services = Services(
        load_settings(data_dir=migrated_db.parent), clock, FakeControls(engine), FakeShell()
    )
    yield Tray(services, lambda: None, lambda: None)
    services.close()


def test_it_records_and_knows_the_projects(tray: Tray, s: Session, d: Demo) -> None:
    ids = {name: d.project(name) for name in ("Zoo", "atlas", "Old", "Atlas v0")}
    s.get_one(ProjectRow, ids["Old"]).archived = True
    merge(s, ids["Atlas v0"], ids["atlas"], NOW)
    s.commit()
    assert tray.state().projects == ()  # only the menu needs them
    state = tray.state(fresh=True)
    assert (state.look, state.lines, state.paused) == (Look.RECORDING, ("Recording",), False)
    assert state.projects == (Choice(ids["atlas"], "atlas"), Choice(ids["Zoo"], "Zoo"))
    assert state.focus is None


def test_pause_and_resume(tray: Tray, clock: FakeClock) -> None:
    tray.pause(60)
    state = tray.state()
    assert (state.look, state.paused) == (Look.PAUSED, True)
    assert state.lines == (f"Paused until {at(NOW + HOUR)}",)
    clock.advance(HOUR)
    assert tray.state().look is Look.RECORDING  # it ends by itself
    tray.pause(None)
    assert tray.state().lines == ("Paused",)
    tray.resume()
    assert not tray.state().paused


def test_a_long_pause_says_the_day(tray: Tray) -> None:
    tray.pause(24 * 60)
    assert tray.state().lines == (f"Paused until {at(NOW + DAY, '%A %H:%M')}",)
    tray.pause(10 * 24 * 60)
    end = ms_to_datetime(NOW + 10 * DAY).astimezone()
    assert tray.state().lines == (f"Paused until {end.day} {end:%b}",)


def test_an_unreadable_pause_file_is_said(tray: Tray, migrated_db: Path) -> None:
    (migrated_db.parent / "pause.json").write_text("{", encoding="utf-8")
    state = tray.state()
    assert (state.look, state.lines) == (Look.PAUSED, ("Paused (its file cannot be read)",))


def test_the_focus_is_shown_while_it_lasts(
    tray: Tray, s: Session, d: Demo, clock: FakeClock
) -> None:
    atlas = d.project("Atlas")
    s.commit()
    tray.focus(atlas)
    state = tray.state()
    assert (state.look, state.lines) == (Look.FOCUS, ("Recording",))
    assert state.focus == Choice(atlas, "Atlas")
    assert state.focus_until == f"until {at(NOW + 2 * HOUR)}"
    clock.advance(2 * HOUR)
    assert (tray.state().look, tray.state().focus) == (Look.RECORDING, None)
    tray.focus(atlas)
    assert tray.state().focus is not None
    clock.advance(MINUTE)
    tray.focus(None)
    assert tray.state().focus is None


def test_an_archived_project_is_no_focus(tray: Tray, s: Session, d: Demo) -> None:
    atlas = d.project("Atlas")
    s.commit()
    tray.focus(atlas)
    s.get_one(ProjectRow, atlas).archived = True
    s.commit()
    assert (tray.state().look, tray.state().focus) == (Look.RECORDING, None)


def test_what_is_broken_comes_first(tray: Tray, checks: list[Check], clock: FakeClock) -> None:
    assert tray.state().look is Look.RECORDING
    checks.append(Check("file watcher", "error", "STOPPED"))
    assert tray.state().look is Look.RECORDING  # not counted again every two seconds
    clock.advance(module.CHECK_MS)
    state = tray.state()
    assert (state.look, state.lines) == (Look.PROBLEM, ("Not working: file watcher",))
    checks.extend(Check(name, "error", "") for name in ("rescanner", "web page", "retention"))
    tray.pause(None)
    state = tray.state(fresh=True)  # the menu opens: at once
    assert state.look is Look.PROBLEM
    assert state.lines == ("Not working: file watcher, rescanner and 2 more", "Paused")


# ------------------------------------------------------------------ the icon and its menu


class FakeIcon:
    """pystray's icon without Windows."""

    def __init__(self, name: str, icon: object, title: str) -> None:
        self.icon, self.title, self.menu = icon, title, None
        self.lost = False
        self.before_menu: Callable[[], None] | None = None
        self.said: list[str] = []
        self.changes: list[bool] = []
        self._visible = False
        self.session_ends: Callable[[], None] | None = None
        self.stopped = threading.Event()

    @property
    def visible(self) -> bool:
        return self._visible

    @visible.setter
    def visible(self, value: bool) -> None:
        if value != self._visible:
            self.changes.append(value)
            self.lost = False
        self._visible = value

    def run(self, setup: Callable[[object], None]) -> None:
        setup(self)
        self.stopped.wait(10)

    def stop(self) -> None:
        self.stopped.set()

    def notify(self, message: str, title: str) -> None:
        self.said.append(message)


class FakeTray:
    def __init__(self) -> None:
        self.now = TrayState(
            Look.RECORDING, ("Recording",), projects=(Choice(1, "Atlas"), Choice(2, "R&D\tlab"))
        )
        self.did: list[object] = []
        self.error: Exception | None = None

    def _do(self, what: object) -> None:
        if self.error:
            raise self.error
        self.did.append(what)

    def state(self, *, fresh: bool = False) -> TrayState:
        if self.error:
            raise self.error
        return self.now

    def open_page(self) -> None:
        self._do("open")

    def pause(self, minutes: int | None) -> None:
        self._do(("pause", minutes))

    def resume(self) -> None:
        self._do("resume")

    def focus(self, project_id: int | None) -> None:
        self._do(("focus", project_id))

    def leave(self) -> None:
        self._do("leave")


@pytest.fixture
def controls() -> FakeTray:
    return FakeTray()


@pytest.fixture
def icon(controls: FakeTray) -> TrayIcon:
    tray = TrayIcon(controls, FakeIcon)
    tray.refresh(menu=True)
    return tray


def shown(tray: TrayIcon) -> Any:
    return tray._icon


def items(tray: TrayIcon) -> dict[str, Any]:
    out = {}
    for item in shown(tray).menu:
        out[item.text] = item
        for sub in item.submenu or ():
            out[f"> {sub.text}"] = sub
    return out


def test_the_menu(icon: TrayIcon, controls: FakeTray) -> None:
    line = "- - - -"
    assert [i.text for i in shown(icon).menu] == [
        "Recording",
        line,
        "Open Magnet",
        line,
        "Pause for 1 hour",
        "Pause until I resume",
        "Project focus: none",
        line,
        "Exit (stops recording)",
    ]
    found = items(icon)
    assert not found["Recording"].enabled
    assert [t for t, i in found.items() if i.default] == ["Open Magnet"]  # also a left click
    for text in found:
        if text != "Recording" and line not in text and not text.startswith("Project"):
            found[text](shown(icon))
    assert controls.did == [
        "open",
        ("pause", 60),
        ("pause", None),
        ("focus", None),
        ("focus", 1),
        ("focus", 2),
        "leave",
    ]


def test_the_menu_while_paused(icon: TrayIcon, controls: FakeTray) -> None:
    controls.now = TrayState(Look.PAUSED, ("Paused until 15:30",), paused=True)
    shown(icon).before_menu()  # a right click
    found = items(icon)
    assert "Resume recording" in found and "Pause for 1 hour" not in found
    assert not found["> No projects yet"].enabled
    found["Resume recording"](shown(icon))
    assert controls.did == ["resume"]


def test_the_focus_in_the_menu_and_the_tooltip(icon: TrayIcon, controls: FakeTray) -> None:
    assert {
        t: i.checked for t, i in items(icon).items() if t.startswith("> ") and "-" not in t
    } == {
        "> None": True,
        "> Atlas": False,
        "> R&&D lab": False,  # a single & would underline the D
    }
    lab = controls.now.projects[1]
    controls.now = TrayState(
        Look.FOCUS, ("Recording",), projects=controls.now.projects, focus=lab,
        focus_until="until 17:05",
    )  # fmt: skip
    icon.refresh(menu=True)
    assert items(icon)["> R&&D lab"].checked and not items(icon)["> None"].checked
    assert "Project focus: R&&D lab until 17:05" in items(icon)
    assert shown(icon).title == "Magnet\nRecording\nFocus: R&D\tlab until 17:05"


def test_long_names_fit_into_what_windows_allows(icon: TrayIcon, controls: FakeTray) -> None:
    long = Choice(1, "x" * 300)
    controls.now = TrayState(
        Look.FOCUS, ("y" * 300, "Paused"), projects=(long,), focus=long, focus_until="until 17:05"
    )
    icon.refresh(menu=True)
    assert len(shown(icon).title) == 127
    assert max(len(text) for text in items(icon)) <= 72
    controls.error = MagnetError("z" * 900)
    items(icon)["Open Magnet"](shown(icon))
    assert len(shown(icon).said[-1]) == 255


def test_a_failed_action_is_said(icon: TrayIcon, controls: FakeTray) -> None:
    menu = items(icon)
    controls.error = MagnetError("the web page is not running")
    menu["Open Magnet"](shown(icon))
    controls.error = OSError("disk")
    menu["Pause for 1 hour"](shown(icon))
    assert shown(icon).said == [
        "The web page is not running",
        "That did not work. To see more: magnet status",
    ]


def test_it_says_when_it_cannot_read_its_own_data(
    icon: TrayIcon, controls: FakeTray, caplog: pytest.LogCaptureFixture
) -> None:
    good = shown(icon).icon
    controls.error = OSError("disk")
    for _ in range(3):
        icon.refresh()
    assert shown(icon).title == "Magnet\nMagnet cannot read its own data"
    assert shown(icon).icon is not good
    assert len(caplog.records) == 1  # not one line every two seconds
    assert icon.health()["errors"] == 3 and icon.health()["last_error"] == "OSError: disk"
    controls.error = None
    icon.refresh()
    assert shown(icon).icon is good and shown(icon).title == "Magnet\nRecording"


def test_an_icon_windows_refused_is_added_again(icon: TrayIcon) -> None:
    assert shown(icon).changes == [True]
    icon.refresh()
    assert shown(icon).changes == [True]
    shown(icon).lost = True  # right after login the taskbar is not ready
    assert not icon.health()["shown"]
    icon.refresh()
    assert shown(icon).changes == [True, False, True]
    assert icon.health()["shown"]


def test_start_and_stop(controls: FakeTray) -> None:
    tray = TrayIcon(controls, FakeIcon, every_s=0.01).start()
    assert tray.health()["alive"]
    controls.now = TrayState(Look.PAUSED, ("Paused",), paused=True)
    deadline = threading.Event()
    for _ in range(200):
        if "Paused" in shown(tray).title:
            break
        deadline.wait(0.01)
    assert shown(tray).title == "Magnet\nPaused"
    tray.stop()
    assert not tray.health()["alive"]


def test_magnet_is_stopped_when_the_user_signs_out(
    controls: FakeTray, monkeypatch: pytest.MonkeyPatch
) -> None:
    waited: list[float] = []
    monkeypatch.setattr(icon_module.time, "sleep", waited.append)
    tray = TrayIcon(controls, FakeIcon, every_s=0.01).start()
    shown(tray).session_ends()
    assert controls.did == ["leave"] and waited == [icon_module._GOODBYE_S]
    tray.stop()
    assert not shown(tray).stopped.is_set()  # its thread is still holding Windows off
    shown(tray).stop()


def test_a_tray_that_cannot_start_says_so(controls: FakeTray) -> None:
    class Broken(FakeIcon):
        def run(self, setup: Callable[[object], None]) -> None:
            raise OSError("no window")

    with pytest.raises(MagnetError, match="could not start"):
        TrayIcon(controls, Broken).start()


def test_every_state_has_its_own_picture() -> None:
    pictures = [draw(look) for look in Look]
    assert {(p.size, p.mode) for p in pictures} == {((64, 64), "RGBA")}
    assert len({p.tobytes() for p in pictures}) == len(Look)
    assert all(p.getpixel((0, 0)) == (0, 0, 0, 0) for p in pictures)
