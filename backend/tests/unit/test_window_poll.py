"""M1.6: the 5-second safety poll catches what hooks miss, without duplicates."""

from __future__ import annotations

import itertools
import threading
import time

import pytest

from magnet.collectors.periodic import PeriodicThread
from magnet.collectors.window_collector import CHILDID_SELF, OBJID_WINDOW, WindowCollector
from magnet.core.clock import FakeClock
from magnet.core.config import load_settings
from magnet.core.errors import ConfigError
from magnet.core.observations import ContextEvent, WindowObservation
from tests.fakes import CODE, FIREFOX, FakeWindow, FakeWindowApi


@pytest.fixture
def api() -> FakeWindowApi:
    return FakeWindowApi(
        windows={
            CODE: FakeWindow(11, "a.py - Visual Studio Code", r"C:\VS Code\Code.exe"),
            FIREFOX: FakeWindow(22, "Docs — Mozilla Firefox", r"C:\Mozilla\firefox.exe"),
        }
    )


@pytest.fixture
def out() -> list[WindowObservation]:
    return []


@pytest.fixture
def collector(api: FakeWindowApi, out: list[WindowObservation]) -> WindowCollector:
    return WindowCollector(api, out.append, FakeClock(0))


def events(out: list[WindowObservation]) -> list[tuple[ContextEvent, str | None]]:
    return [(o.event, o.process_name) for o in out]


# ------------------------------------------------------------------ poll logic


def test_missed_switch_caught_by_poll(
    collector: WindowCollector, api: FakeWindowApi, out: list[WindowObservation]
) -> None:
    api.foreground = CODE
    collector.on_foreground(CODE)
    api.foreground = FIREFOX  # the user switched, but the hook event was lost
    assert collector.poll() is True
    assert events(out) == [
        (ContextEvent.FOREGROUND, "Code.exe"),
        (ContextEvent.POLL, "firefox.exe"),
    ]
    assert out[1].window_title == "Docs — Mozilla Firefox"
    assert collector.health.poll_catches == 1


def test_missed_title_change_caught_by_poll(
    collector: WindowCollector, api: FakeWindowApi, out: list[WindowObservation]
) -> None:
    api.foreground = CODE
    collector.on_foreground(CODE)
    api.windows[CODE].title = "b.py - Visual Studio Code"  # NAMECHANGE lost
    assert collector.poll() is True
    assert out[-1].event is ContextEvent.POLL
    assert out[-1].window_title == "b.py - Visual Studio Code"
    assert out[-1].process_name == "Code.exe"


def test_poll_with_nothing_changed_stores_nothing(
    collector: WindowCollector, api: FakeWindowApi, out: list[WindowObservation]
) -> None:
    api.foreground = CODE
    collector.on_foreground(CODE)
    for _ in range(100):
        assert collector.poll() is False
    assert len(out) == 1
    assert collector.health.polls == 100 and collector.health.poll_catches == 0


def test_first_poll_records_starting_window(
    collector: WindowCollector, api: FakeWindowApi, out: list[WindowObservation]
) -> None:
    api.foreground = FIREFOX
    assert collector.poll() is True
    assert collector.poll() is False
    assert events(out) == [(ContextEvent.POLL, "firefox.exe")]


def test_late_hook_event_after_poll_is_not_a_duplicate(
    collector: WindowCollector, api: FakeWindowApi, out: list[WindowObservation]
) -> None:
    api.foreground = FIREFOX
    collector.poll()  # poll sees the switch first
    collector.on_foreground(FIREFOX)  # then the (late) hook event arrives
    collector.on_name_change(FIREFOX, OBJID_WINDOW, CHILDID_SELF)
    assert events(out) == [(ContextEvent.POLL, "firefox.exe")]


def test_stale_hook_event_skipped(
    collector: WindowCollector, api: FakeWindowApi, out: list[WindowObservation]
) -> None:
    """User went CODE -> FIREFOX fast; the poll saw FIREFOX before CODE's hook arrived."""
    api.foreground = FIREFOX
    collector.poll()
    collector.on_foreground(CODE)  # late event for a window no longer in front
    assert events(out) == [(ContextEvent.POLL, "firefox.exe")]
    assert collector.current is not None and collector.current.hwnd == FIREFOX
    assert collector.health.stale_skipped == 1


def test_no_foreground_window_ignored(
    collector: WindowCollector, out: list[WindowObservation]
) -> None:
    assert collector.poll() is False  # api.foreground == 0
    assert out == []


def test_poll_survives_api_errors(
    collector: WindowCollector, api: FakeWindowApi, out: list[WindowObservation]
) -> None:
    def broken() -> int:
        raise OSError("boom")

    api.foreground_window = broken  # type: ignore[method-assign]
    assert collector.poll() is False
    assert collector.health.errors == 1 and out == []


def test_title_lookup_error_during_poll(
    collector: WindowCollector, api: FakeWindowApi, out: list[WindowObservation]
) -> None:
    api.foreground = CODE
    collector.on_foreground(CODE)

    def broken(_hwnd: int) -> str | None:
        raise OSError("gone")

    api.window_title = broken  # type: ignore[method-assign,assignment]
    assert collector.poll() is False
    assert len(out) == 1 and collector.health.errors == 1


def test_hooks_and_poll_racing_never_duplicate(api: FakeWindowApi) -> None:
    """Hook thread and poll thread hammer the collector at once: each change once."""
    out: list[WindowObservation] = []
    lock = threading.Lock()

    def emit(o: WindowObservation) -> None:
        with lock:
            out.append(o)

    c = WindowCollector(api, emit, FakeClock(0))
    switches = [CODE, FIREFOX] * 200
    stop = threading.Event()

    def hooks() -> None:
        for hwnd in switches:
            api.foreground = hwnd
            c.on_foreground(hwnd)
        stop.set()

    def poller() -> None:
        while not stop.is_set():
            c.poll()

    threads = [threading.Thread(target=hooks), threading.Thread(target=poller)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    # Every stored observation must differ from the one before it.
    for prev, cur in itertools.pairwise(out):
        assert (prev.hwnd, prev.window_title) != (cur.hwnd, cur.window_title)
    assert len(out) <= len(switches)


# ------------------------------------------------------------------ periodic thread


def test_periodic_thread_runs_and_stops_promptly() -> None:
    ticks: list[float] = []
    t = PeriodicThread(lambda: ticks.append(time.monotonic()), 0.02, name="t").start()
    time.sleep(0.2)
    start = time.monotonic()
    t.stop()
    assert time.monotonic() - start < 0.5  # stop doesn't wait out the interval
    assert not t.is_alive
    assert len(ticks) >= 3 and t.runs == len(ticks)


def test_periodic_thread_keeps_going_after_errors() -> None:
    calls = 0

    def flaky() -> None:
        nonlocal calls
        calls += 1
        if calls % 2:
            raise RuntimeError("odd call")

    t = PeriodicThread(flaky, 0.01, name="flaky", run_immediately=True).start()
    time.sleep(0.15)
    t.stop()
    assert calls >= 4
    assert t.errors >= 2 and t.last_error == "RuntimeError"  # its words may be private


def test_periodic_thread_stop_before_first_run() -> None:
    ran: list[int] = []
    t = PeriodicThread(lambda: ran.append(1), 10.0, name="slow").start()
    t.stop()
    assert ran == [] and not t.is_alive


def test_periodic_thread_rejects_bad_interval() -> None:
    with pytest.raises(ValueError):
        PeriodicThread(lambda: None, 0, name="bad")


def test_stop_before_start_is_harmless() -> None:
    PeriodicThread(lambda: None, 1.0, name="never").stop()


# ------------------------------------------------------------------ setting


def test_poll_interval_setting() -> None:
    assert load_settings().window_poll_interval_s == 5.0
    assert load_settings(window_poll_interval_s=2).window_poll_interval_s == 2.0
    with pytest.raises(ConfigError):
        load_settings(window_poll_interval_s=0.1)
