"""Injectable time source.

All timestamps in Magnet are UTC integers in milliseconds (spec §9). Code that
needs "now" takes a ``Clock`` instead of calling ``time`` directly, so tests and
replay can control time.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Protocol


class Clock(Protocol):
    """Source of the current UTC time in milliseconds."""

    def now_ms(self) -> int: ...


class SystemClock:
    """Real wall-clock time."""

    def now_ms(self) -> int:
        return time.time_ns() // 1_000_000


class FakeClock:
    """Manually controlled clock for tests and replay."""

    def __init__(self, start_ms: int = 0) -> None:
        self._now = start_ms

    def now_ms(self) -> int:
        return self._now

    def advance(self, ms: int) -> int:
        """Move time forward by ``ms`` milliseconds and return the new time."""
        if ms < 0:
            raise ValueError("FakeClock cannot move backwards; use set()")
        self._now += ms
        return self._now

    def set(self, ms: int) -> None:
        self._now = ms


def ms_to_datetime(ms: int) -> datetime:
    """Convert UTC milliseconds to an aware UTC datetime."""
    return datetime.fromtimestamp(ms / 1000, tz=UTC)


def datetime_to_ms(dt: datetime) -> int:
    """Convert an aware datetime to UTC milliseconds. Naive datetimes are rejected."""
    if dt.tzinfo is None:
        raise ValueError("naive datetime: attach a timezone first")
    return int(dt.timestamp() * 1000)
