"""Idle, lock and sleep detection (spec §5.2).

``IdleDetector.check()`` runs every few seconds (on a ``PeriodicThread``) and
emits an observation only when something changes:

- **idle_start / idle_end** — no keyboard or mouse input for ``threshold`` (5 min
  by default). Timestamps are back-dated to when input actually stopped / resumed,
  so sessions end where the work ended, not when the check happened to run.
- **lock / unlock** — the workstation was locked or unlocked.
- **suspend / resume** — the machine slept. Detected from a gap between checks
  much longer than the check interval: ``suspend`` is stamped at the last check
  before the gap, ``resume`` at the first check after it.

Lock and sleep end the current session; idle does not end a project (spec §5.2).
Detection is by polling — no keyboard hooks (spec §21: antivirus friction), no
hidden window for session messages.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from magnet.core.clock import Clock
from magnet.core.logging import get_logger
from magnet.core.observations import ContextEvent, WindowObservation

log = get_logger(__name__)


class InputApi(Protocol):
    """``win32.Win32InputApi`` is the real one."""

    def idle_ms(self) -> int: ...
    def is_locked(self) -> bool: ...


@dataclass(slots=True)
class IdleHealth:
    checks: int = 0
    errors: int = 0
    last_error: str | None = None


Emit = Callable[[WindowObservation], object]


class IdleDetector:
    def __init__(
        self,
        api: InputApi,
        emit: Emit,
        clock: Clock,
        *,
        threshold_ms: int,
        check_interval_ms: int,
        sleep_gap_ms: int | None = None,
    ) -> None:
        if threshold_ms <= 0 or check_interval_ms <= 0:
            raise ValueError("threshold and interval must be positive")
        self._api = api
        self._emit = emit
        self._clock = clock
        self.threshold_ms = threshold_ms
        # A gap this long between two checks means the machine was asleep.
        self.sleep_gap_ms = sleep_gap_ms or max(6 * check_interval_ms, 60_000)
        self._last_check: int | None = None
        self.idle = False
        self.locked = False
        self.health = IdleHealth()

    def check(self) -> None:
        now = self._clock.now_ms()
        self.health.checks += 1
        last, self._last_check = self._last_check, now

        if last is not None and now - last >= self.sleep_gap_ms:
            self._send(ContextEvent.SUSPEND, last)
            self._send(ContextEvent.RESUME, now)

        try:
            locked = self._api.is_locked()
            idle_ms = self._api.idle_ms()
        except Exception as exc:
            self.health.errors += 1
            self.health.last_error = f"{type(exc).__name__}: {exc}"
            log.warning("idle check failed", extra={"error": self.health.last_error})
            return

        if locked != self.locked:
            self.locked = locked
            self._send(ContextEvent.LOCK if locked else ContextEvent.UNLOCK, now)

        is_idle = idle_ms >= self.threshold_ms
        if is_idle != self.idle:
            self.idle = is_idle
            # Back-date to the last input: that is when the work actually stopped
            # (idle_start) or resumed (idle_end). Never before the previous check
            # for idle_end, never in the future.
            moment = max(0, now - idle_ms)
            if not is_idle and last is not None:
                moment = max(moment, last)
            self._send(
                ContextEvent.IDLE_START if is_idle else ContextEvent.IDLE_END, min(moment, now)
            )

    def _send(self, event: ContextEvent, ts: int) -> None:
        obs = WindowObservation(ts=ts, event=event, idle=event is ContextEvent.IDLE_START)
        try:
            self._emit(obs)
        except Exception as exc:
            self.health.errors += 1
            self.health.last_error = f"emit failed: {type(exc).__name__}: {exc}"
            log.warning("idle emit failed", extra={"error": self.health.last_error})
