"""M1.5: window collector logic, driven by simulated events."""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from magnet.collectors.window_collector import (
    CHILDID_SELF,
    EVENT_OBJECT_NAMECHANGE,
    EVENT_SYSTEM_FOREGROUND,
    OBJID_WINDOW,
    WindowCollector,
)
from magnet.core.clock import FakeClock
from magnet.core.observations import ContextEvent, WindowObservation

OBJID_TITLEBAR = -2  # a non-window object id


@dataclass
class FakeWindow:
    pid: int | None
    title: str | None
    exe: str | None = None


@dataclass
class FakeWindowApi:
    windows: dict[int, FakeWindow] = field(default_factory=dict)
    foreground: int = 0
    fail_pid: bool = False

    def foreground_window(self) -> int:
        return self.foreground

    def window_title(self, hwnd: int) -> str | None:
        w = self.windows.get(hwnd)
        return w.title if w else None

    def window_pid(self, hwnd: int) -> int | None:
        if self.fail_pid:
            raise OSError("boom")
        w = self.windows.get(hwnd)
        return w.pid if w else None

    def process_image(self, pid: int) -> str | None:
        for w in self.windows.values():
            if w.pid == pid:
                return w.exe  # None = access denied
        return None


CODE = 0x100
FIREFOX = 0x200
SECURE = 0x300


@pytest.fixture
def api() -> FakeWindowApi:
    return FakeWindowApi(
        windows={
            CODE: FakeWindow(11, "a.py - project - Visual Studio Code", r"C:\VS Code\Code.exe"),
            FIREFOX: FakeWindow(22, "Docs — Mozilla Firefox", r"C:\Mozilla\firefox.exe"),
            SECURE: FakeWindow(33, "Protected thing", None),  # Windows denies access
        }
    )


@pytest.fixture
def out() -> list[WindowObservation]:
    return []


@pytest.fixture
def collector(api: FakeWindowApi, out: list[WindowObservation]) -> WindowCollector:
    return WindowCollector(api, out.append, FakeClock(5_000))


def test_foreground_emits_full_observation(
    collector: WindowCollector, out: list[WindowObservation]
) -> None:
    collector.on_winevent(EVENT_SYSTEM_FOREGROUND, CODE, OBJID_WINDOW, CHILDID_SELF)
    [obs] = out
    assert obs.event is ContextEvent.FOREGROUND
    assert obs.ts == 5_000
    assert obs.hwnd == CODE and obs.pid == 11
    assert obs.process_name == "Code.exe"
    assert obs.exe_path == r"C:\VS Code\Code.exe"
    assert obs.window_title == "a.py - project - Visual Studio Code"


def test_title_change_of_foreground_window(
    collector: WindowCollector, api: FakeWindowApi, out: list[WindowObservation]
) -> None:
    collector.on_foreground(CODE)
    api.windows[CODE].title = "b.py - project - Visual Studio Code"
    collector.on_winevent(EVENT_OBJECT_NAMECHANGE, CODE, OBJID_WINDOW, CHILDID_SELF)
    assert [o.event for o in out] == [ContextEvent.FOREGROUND, ContextEvent.TITLE_CHANGE]
    assert out[1].window_title == "b.py - project - Visual Studio Code"
    assert out[1].process_name == "Code.exe"  # process info carried over


def test_name_change_of_background_window_ignored(
    collector: WindowCollector, api: FakeWindowApi, out: list[WindowObservation]
) -> None:
    collector.on_foreground(CODE)
    api.windows[FIREFOX].title = "Other page — Mozilla Firefox"
    collector.on_name_change(FIREFOX, OBJID_WINDOW, CHILDID_SELF)
    assert len(out) == 1


def test_name_change_of_child_object_ignored(
    collector: WindowCollector, api: FakeWindowApi, out: list[WindowObservation]
) -> None:
    collector.on_foreground(CODE)
    api.windows[CODE].title = "changed"
    collector.on_name_change(CODE, OBJID_TITLEBAR, CHILDID_SELF)
    collector.on_name_change(CODE, OBJID_WINDOW, 7)  # a child element
    assert len(out) == 1


def test_unchanged_title_not_repeated(
    collector: WindowCollector, out: list[WindowObservation]
) -> None:
    collector.on_foreground(CODE)
    for _ in range(10):
        collector.on_name_change(CODE, OBJID_WINDOW, CHILDID_SELF)
    assert len(out) == 1


def test_name_change_before_any_foreground_ignored(
    collector: WindowCollector, out: list[WindowObservation]
) -> None:
    collector.on_name_change(CODE, OBJID_WINDOW, CHILDID_SELF)
    assert out == []


def test_access_denied_is_unknown_process_not_failure(
    collector: WindowCollector, out: list[WindowObservation]
) -> None:
    collector.on_foreground(SECURE)
    [obs] = out
    assert obs.pid == 33
    assert obs.process_name is None and obs.exe_path is None
    assert obs.window_title == "Protected thing"
    assert collector.health.errors == 0  # expected, not an error


def test_lookup_exception_still_emits(
    collector: WindowCollector, api: FakeWindowApi, out: list[WindowObservation]
) -> None:
    api.fail_pid = True
    collector.on_foreground(CODE)
    [obs] = out
    assert obs.hwnd == CODE and obs.pid is None
    assert collector.health.errors == 1


def test_null_hwnd_ignored(collector: WindowCollector, out: list[WindowObservation]) -> None:
    collector.on_winevent(EVENT_SYSTEM_FOREGROUND, 0, OBJID_WINDOW, CHILDID_SELF)
    assert out == []


def test_unrelated_events_counted_but_ignored(
    collector: WindowCollector, out: list[WindowObservation]
) -> None:
    collector.on_winevent(0x8005, CODE, OBJID_WINDOW, CHILDID_SELF)  # EVENT_OBJECT_FOCUS
    assert out == [] and collector.health.events == 1


def test_emit_failure_does_not_raise(api: FakeWindowApi) -> None:
    def broken(_obs: WindowObservation) -> None:
        raise RuntimeError("queue stopped")

    c = WindowCollector(api, broken, FakeClock(0))
    c.on_foreground(CODE)  # must not raise into the hook thread
    assert c.health.errors == 1 and c.health.emitted == 0
    assert c.health.last_error is not None and "queue stopped" in c.health.last_error


def test_switching_sequence(
    collector: WindowCollector, api: FakeWindowApi, out: list[WindowObservation]
) -> None:
    collector.on_foreground(CODE)
    collector.on_foreground(FIREFOX)
    api.windows[FIREFOX].title = "Page 2 — Mozilla Firefox"
    collector.on_name_change(FIREFOX, OBJID_WINDOW, CHILDID_SELF)
    api.windows[CODE].title = "c.py - project - Visual Studio Code"  # now background
    collector.on_name_change(CODE, OBJID_WINDOW, CHILDID_SELF)
    assert [(o.event, o.process_name) for o in out] == [
        (ContextEvent.FOREGROUND, "Code.exe"),
        (ContextEvent.FOREGROUND, "firefox.exe"),
        (ContextEvent.TITLE_CHANGE, "firefox.exe"),
    ]
    assert collector.current is not None and collector.current.hwnd == FIREFOX
