"""A background thread that runs a task every N seconds.

Used for the 5-second window poll now, and later for idle checks, the
15-minute rescan and the engine tick. An exception in the task is logged and
counted, and the loop carries on: a collector must not silently die (spec §17).
``stop()`` wakes the thread at once instead of waiting out the interval.
"""

from __future__ import annotations

import threading
from collections.abc import Callable

from magnet.core.logging import describe, get_logger

log = get_logger(__name__)


class PeriodicThread:
    def __init__(
        self,
        task: Callable[[], object],
        interval_s: float,
        *,
        name: str,
        run_immediately: bool = False,
    ) -> None:
        if interval_s <= 0:
            raise ValueError("interval_s must be positive")
        self._task = task
        self._interval = interval_s
        self._run_immediately = run_immediately
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name=name, daemon=True)
        self.runs = 0
        self.errors = 0
        self.last_error: str | None = None

    @property
    def name(self) -> str:
        return self._thread.name

    @property
    def is_alive(self) -> bool:
        return self._thread.is_alive()

    def start(self) -> PeriodicThread:
        self._thread.start()
        return self

    def stop(self, timeout_s: float = 5.0) -> None:
        self._stop.set()
        if self._thread.ident is not None:
            self._thread.join(timeout_s)

    def _run(self) -> None:
        if not self._run_immediately and self._stop.wait(self._interval):
            return
        while not self._stop.is_set():
            try:
                self._task()
            except Exception as exc:
                self.errors += 1
                self.last_error = describe(exc)  # shown in the status
                log.exception("periodic task failed", extra={"task": self._thread.name})
            self.runs += 1
            if self._stop.wait(self._interval):
                return
