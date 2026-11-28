"""M1.19: screenshot detection and window-in-front-at-arrival lookup."""

from __future__ import annotations

from pathlib import Path

import pytest

from magnet.collectors.known_folders import WatchedFolder
from magnet.core.observations import ContextEvent, WindowObservation
from magnet.origin.screenshot import ForegroundHistory, is_screenshot

T0 = 1_800_000_000_000
SHOTS = WatchedFolder("screenshots", Path(r"C:\Users\PC\Pictures\Screenshots"), "known", True)
PICS = WatchedFolder("pictures", Path(r"C:\Users\PC\Pictures"), "known", True)
FOLDERS = [PICS, SHOTS]


def win(ts: int, process: str | None, title: str | None = None, **kw: object) -> WindowObservation:
    return WindowObservation(
        ts=ts,
        event=kw.pop("event", ContextEvent.FOREGROUND),  # type: ignore[arg-type]
        process_name=process,
        window_title=title,
        **kw,  # type: ignore[arg-type]
    )


def mark(ts: int, event: ContextEvent) -> WindowObservation:
    return WindowObservation(ts=ts, event=event)


# ------------------------------------------------------------------ detection


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        (r"C:\Users\PC\Pictures\Screenshots\anything.png", True),  # the folder decides
        (r"C:\Users\PC\Pictures\Screenshots\notes.txt", False),  # not an image
        (r"C:\Users\PC\Desktop\Screenshot 2026-11-28 140322.png", True),
        (r"C:\Users\PC\Downloads\Screenshot (12).png", True),
        (r"C:\Users\PC\Desktop\Capture d’écran 2026-11-28 140322.png", True),  # noqa: RUF001
        (r"C:\Users\PC\Desktop\Screen Shot 2026-11-28 at 14.03.22.png", True),
        (r"C:\Users\PC\Documents\ShareX\Screenshots\2026-11\Code_AbC12dEf34.png", True),
        (r"C:\Users\PC\Pictures\holiday.jpg", False),
        (r"C:\Users\PC\Desktop\project\Code_AbC12dEf34.png", False),  # ShareX-like name elsewhere
        (r"C:\Users\PC\Desktop\screenshots-of-bug.pdf", False),
    ],
)
def test_is_screenshot(path: str, expected: bool) -> None:
    assert is_screenshot(path, FOLDERS) is expected


# ------------------------------------------------------------------ context at arrival


@pytest.fixture
def history() -> ForegroundHistory:
    return ForegroundHistory()


def test_window_in_front_at_arrival(history: ForegroundHistory) -> None:
    history.add(win(T0, "Code.exe", "TaskController.java - project - VS Code"))
    history.add(win(T0 + 60_000, "firefox.exe", "Docs — Mozilla Firefox"))
    ctx = history.context_at(T0 + 30_000)  # screenshot taken while VS Code was in front
    assert ctx is not None and ctx.window.process_name == "Code.exe"
    assert ctx.window_since_ms == T0 and ctx.tool is None


def test_later_switch_does_not_change_the_answer(history: ForegroundHistory) -> None:
    """Processing happens seconds later, after the user moved on: the answer must not move."""
    history.add(win(T0, "Code.exe", "a.py - project"))
    shot_ts = T0 + 1_000
    history.add(win(T0 + 3_000, "firefox.exe", "YouTube"))  # switched before we processed it
    ctx = history.context_at(shot_ts)
    assert ctx is not None and ctx.window.process_name == "Code.exe"


def test_title_change_counts(history: ForegroundHistory) -> None:
    history.add(win(T0, "Code.exe", "a.py - project"))
    history.add(
        win(T0 + 5_000, "Code.exe", "b.py - other-project", event=ContextEvent.TITLE_CHANGE)
    )
    ctx = history.context_at(T0 + 6_000)
    assert ctx is not None and ctx.window.window_title == "b.py - other-project"


def test_snipping_tool_overlay_is_skipped(history: ForegroundHistory) -> None:
    history.add(win(T0, "Photoshop.exe", "banner.psd @ 100%"))
    history.add(win(T0 + 2_000, "ScreenClippingHost.exe", "Screen snipping"))
    ctx = history.context_at(T0 + 3_000)
    assert ctx is not None and ctx.window.process_name == "Photoshop.exe"
    assert ctx.tool == "ScreenClippingHost.exe"


def test_sharex_then_its_editor_both_skipped(history: ForegroundHistory) -> None:
    history.add(win(T0, "Code.exe", "x - project"))
    history.add(win(T0 + 1_000, "ShareX.exe", "ShareX"))
    history.add(win(T0 + 1_500, "SnippingTool.exe", "Snipping Tool"))
    ctx = history.context_at(T0 + 2_000)
    assert ctx is not None and ctx.window.process_name == "Code.exe"


@pytest.mark.parametrize("blank", [ContextEvent.LOCK, ContextEvent.SUSPEND, ContextEvent.PAUSED])
def test_no_context_while_locked_asleep_or_paused(
    history: ForegroundHistory, blank: ContextEvent
) -> None:
    history.add(win(T0, "Code.exe", "x - project"))
    history.add(mark(T0 + 1_000, blank))
    assert history.context_at(T0 + 2_000) is None
    assert history.context_at(T0 + 500) is not None  # before it: fine


def test_after_unlock_waits_for_a_window_event(history: ForegroundHistory) -> None:
    history.add(win(T0, "Code.exe", "x - project"))
    history.add(mark(T0 + 1_000, ContextEvent.LOCK))
    history.add(mark(T0 + 60_000, ContextEvent.UNLOCK))
    assert history.context_at(T0 + 61_000) is None  # unknown until a window is seen again
    history.add(win(T0 + 62_000, "Code.exe", "x - project", event=ContextEvent.POLL))
    ctx = history.context_at(T0 + 63_000)
    assert ctx is not None and ctx.window.process_name == "Code.exe"


def test_excluded_window_in_front_gives_no_context(history: ForegroundHistory) -> None:
    history.add(win(T0, "Code.exe", "x - project"))
    history.add(WindowObservation(ts=T0 + 1_000, event=ContextEvent.FOREGROUND, excluded=True))
    assert history.context_at(T0 + 2_000) is None


def test_nothing_known_before_arrival(history: ForegroundHistory) -> None:
    history.add(win(T0 + 10_000, "Code.exe"))
    assert history.context_at(T0) is None


def test_history_is_bounded(history: ForegroundHistory) -> None:
    h = ForegroundHistory(keep_ms=60_000, max_items=100)
    for i in range(1_000):
        h.add(win(T0 + i * 1_000, f"app{i}.exe"))
    assert h.context_at(T0) is None  # far beyond keep_ms: forgotten
    ctx = h.context_at(T0 + 999_000)
    assert ctx is not None and ctx.window.process_name == "app999.exe"


def test_idle_events_are_ignored(history: ForegroundHistory) -> None:
    history.add(win(T0, "Code.exe"))
    history.add(mark(T0 + 1_000, ContextEvent.IDLE_START))
    ctx = history.context_at(T0 + 2_000)
    assert ctx is not None and ctx.window.process_name == "Code.exe"
