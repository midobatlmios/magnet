from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta, timezone

import pytest

from magnet.core.clock import FakeClock, SystemClock, datetime_to_ms, ms_to_datetime


def test_system_clock_is_utc_milliseconds() -> None:
    before = int(time.time() * 1000)
    now = SystemClock().now_ms()
    after = int(time.time() * 1000)
    assert before - 1 <= now <= after + 1


def test_fake_clock_advance_and_set() -> None:
    clock = FakeClock(1_000)
    assert clock.now_ms() == 1_000
    assert clock.advance(500) == 1_500
    clock.set(42)
    assert clock.now_ms() == 42


def test_fake_clock_refuses_to_go_backwards() -> None:
    with pytest.raises(ValueError):
        FakeClock(10).advance(-1)


def test_ms_datetime_round_trip() -> None:
    ms = 1_795_000_000_123
    dt = ms_to_datetime(ms)
    assert dt.tzinfo is UTC
    assert datetime_to_ms(dt) == ms


def test_datetime_to_ms_respects_timezone() -> None:
    utc = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
    plus_one = datetime(2026, 11, 28, 13, 0, tzinfo=timezone(timedelta(hours=1)))
    assert datetime_to_ms(utc) == datetime_to_ms(plus_one)


def test_naive_datetime_rejected() -> None:
    with pytest.raises(ValueError):
        datetime_to_ms(datetime(2026, 11, 28))  # noqa: DTZ001
