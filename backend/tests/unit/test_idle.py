"""M1.7: idle, lock and sleep detection with a fake input source and fake clock."""

from __future__ import annotations

from dataclasses import dataclass

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from magnet.collectors.context_sink import ContextSink
from magnet.collectors.idle import IdleDetector
from magnet.core.clock import FakeClock
from magnet.core.config import load_settings
from magnet.core.errors import ConfigError
from magnet.core.observations import ContextEvent, WindowObservation
from magnet.database.models import ContextLogRow
from magnet.database.write_queue import WriteQueue
from magnet.privacy.exclusions import ExclusionSet
from magnet.privacy.redaction import PrivacyFilter

SEC = 1_000
MIN = 60 * SEC
T0 = 1_800_000_000_000
THRESHOLD = 5 * MIN
INTERVAL = 5 * SEC


@dataclass
class FakeInput:
    clock: FakeClock
    last_input: int
    locked: bool = False
    fail: bool = False

    def idle_ms(self) -> int:
        if self.fail:
            raise OSError("GetLastInputInfo failed")
        return self.clock.now_ms() - self.last_input

    def is_locked(self) -> bool:
        return self.locked

    def type_something(self) -> None:
        self.last_input = self.clock.now_ms()


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(T0)


@pytest.fixture
def user(clock: FakeClock) -> FakeInput:
    return FakeInput(clock, last_input=T0)


@pytest.fixture
def out() -> list[WindowObservation]:
    return []


@pytest.fixture
def det(user: FakeInput, out: list[WindowObservation], clock: FakeClock) -> IdleDetector:
    return IdleDetector(user, out.append, clock, threshold_ms=THRESHOLD, check_interval_ms=INTERVAL)


def run_for(det: IdleDetector, clock: FakeClock, ms: int) -> None:
    """Advance time in check-interval steps, checking each time (like the thread)."""
    end = clock.now_ms() + ms
    while clock.now_ms() < end:
        clock.advance(INTERVAL)
        det.check()


def evs(out: list[WindowObservation]) -> list[tuple[ContextEvent, int]]:
    return [(o.event, o.ts) for o in out]


# ------------------------------------------------------------------ idle


def test_active_user_produces_nothing(
    det: IdleDetector, user: FakeInput, clock: FakeClock, out: list[WindowObservation]
) -> None:
    for _ in range(200):  # ~17 minutes of steady typing
        clock.advance(INTERVAL)
        user.type_something()
        det.check()
    assert out == []


def test_idle_start_backdated_to_last_input(
    det: IdleDetector, user: FakeInput, clock: FakeClock, out: list[WindowObservation]
) -> None:
    clock.advance(30 * SEC)
    user.type_something()  # last input at T0 + 30 s
    run_for(det, clock, 10 * MIN)
    assert evs(out) == [(ContextEvent.IDLE_START, T0 + 30 * SEC)]
    assert out[0].idle is True
    assert det.idle


def test_idle_end_when_input_resumes(
    det: IdleDetector, user: FakeInput, clock: FakeClock, out: list[WindowObservation]
) -> None:
    run_for(det, clock, 10 * MIN)  # idle from T0
    clock.advance(2 * SEC)
    user.type_something()
    back = clock.now_ms()
    clock.advance(3 * SEC)
    det.check()
    assert evs(out) == [(ContextEvent.IDLE_START, T0), (ContextEvent.IDLE_END, back)]
    assert out[1].idle is False and not det.idle


def test_no_repeated_idle_events(
    det: IdleDetector, clock: FakeClock, out: list[WindowObservation]
) -> None:
    run_for(det, clock, 60 * MIN)
    assert [o.event for o in out] == [ContextEvent.IDLE_START]


def test_exactly_at_threshold_is_idle(
    det: IdleDetector, clock: FakeClock, out: list[WindowObservation]
) -> None:
    clock.set(T0 + THRESHOLD - 1)
    det.check()
    assert out == []
    clock.set(T0 + THRESHOLD)
    det.check()
    assert [o.event for o in out] == [ContextEvent.IDLE_START]


# ------------------------------------------------------------------ lock


def test_lock_and_unlock(
    det: IdleDetector, user: FakeInput, clock: FakeClock, out: list[WindowObservation]
) -> None:
    det.check()
    clock.advance(INTERVAL)
    user.locked = True
    det.check()
    locked_at = clock.now_ms()
    run_for(det, clock, 30 * SEC)  # still locked: no repeats
    user.locked = False
    user.type_something()
    clock.advance(INTERVAL)
    det.check()
    assert [o.event for o in out] == [ContextEvent.LOCK, ContextEvent.UNLOCK]
    assert out[0].ts == locked_at


def test_long_lock_also_goes_idle_then_returns(
    det: IdleDetector, user: FakeInput, clock: FakeClock, out: list[WindowObservation]
) -> None:
    user.locked = True
    det.check()
    run_for(det, clock, 20 * MIN)
    user.locked = False
    user.type_something()
    clock.advance(INTERVAL)
    det.check()
    assert [o.event for o in out] == [
        ContextEvent.LOCK,
        ContextEvent.IDLE_START,
        ContextEvent.UNLOCK,
        ContextEvent.IDLE_END,
    ]


# ------------------------------------------------------------------ sleep


def test_sleep_detected_from_gap(
    det: IdleDetector, user: FakeInput, clock: FakeClock, out: list[WindowObservation]
) -> None:
    det.check()
    went_to_sleep = clock.now_ms()
    clock.advance(8 * 60 * MIN)  # overnight: no checks ran
    user.type_something()  # woke up and typed
    det.check()
    woke = clock.now_ms()
    assert evs(out)[:2] == [(ContextEvent.SUSPEND, went_to_sleep), (ContextEvent.RESUME, woke)]


def test_normal_gaps_are_not_sleep(
    det: IdleDetector, user: FakeInput, clock: FakeClock, out: list[WindowObservation]
) -> None:
    det.check()
    clock.advance(50 * SEC)  # a slow check, but under the 60 s sleep gap
    user.type_something()
    det.check()
    assert out == []
    assert det.sleep_gap_ms == 60 * SEC


def test_first_check_never_reports_sleep(
    det: IdleDetector, user: FakeInput, clock: FakeClock, out: list[WindowObservation]
) -> None:
    clock.advance(24 * 60 * MIN)
    user.type_something()
    det.check()
    assert out == []


# ------------------------------------------------------------------ robustness


def test_api_error_counted_not_raised(
    det: IdleDetector, user: FakeInput, out: list[WindowObservation]
) -> None:
    user.fail = True
    det.check()
    assert out == [] and det.health.errors == 1
    assert det.health.last_error is not None and "GetLastInputInfo" in det.health.last_error


def test_emit_error_counted_not_raised(user: FakeInput, clock: FakeClock) -> None:
    def broken(_o: WindowObservation) -> None:
        raise RuntimeError("queue stopped")

    d = IdleDetector(user, broken, clock, threshold_ms=THRESHOLD, check_interval_ms=INTERVAL)
    clock.advance(THRESHOLD)
    d.check()
    assert d.health.errors == 1


def test_bad_parameters_rejected(user: FakeInput, clock: FakeClock) -> None:
    with pytest.raises(ValueError):
        IdleDetector(user, print, clock, threshold_ms=0, check_interval_ms=INTERVAL)


def test_settings() -> None:
    s = load_settings()
    assert (s.idle_threshold_s, s.idle_check_interval_s) == (300, 5.0)
    assert load_settings(idle_threshold_s=600).idle_threshold_s == 600
    with pytest.raises(ConfigError):
        load_settings(idle_threshold_s=5)


# ------------------------------------------------------------------ into storage


def test_idle_events_stored_through_sink(engine: Engine, user: FakeInput, clock: FakeClock) -> None:
    with WriteQueue(engine) as q:
        sink = ContextSink(q, PrivacyFilter(ExclusionSet()))
        d = IdleDetector(
            user, sink.record, clock, threshold_ms=THRESHOLD, check_interval_ms=INTERVAL
        )
        run_for(d, clock, 10 * MIN)
    with Session(engine) as s:
        rows = s.scalars(select(ContextLogRow)).all()
    assert [(r.event, r.idle, r.ts) for r in rows] == [(ContextEvent.IDLE_START, True, T0)]
    assert rows[0].window_title is None and rows[0].process_name is None
