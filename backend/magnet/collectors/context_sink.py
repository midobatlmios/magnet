"""Where window/idle collectors hand off observations.

The sink is the only path from a collector to storage. Every observation passes
two gates, in order:

1. **Pause** — while recording is paused, observations are dropped, not stored.
   The moments recording stops and starts again are stored as bare ``paused`` /
   ``unpaused`` markers (time + event only), so sessions end at a pause.
2. **Privacy filter** — excluded apps and sensitive titles are stripped (M1.3).

Nothing un-filtered can reach the write queue (spec §10).
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from concurrent.futures import Future

from sqlalchemy.orm import Session

from magnet.core.clock import Clock
from magnet.core.observations import ContextEvent, WindowObservation
from magnet.database.models import ContextLogRow
from magnet.database.write_queue import WriteQueue
from magnet.privacy.pause import PauseControl
from magnet.privacy.redaction import PrivacyFilter


class ContextSink:
    def __init__(
        self,
        queue: WriteQueue,
        privacy: PrivacyFilter,
        pause: PauseControl | None = None,
        clock: Clock | None = None,
        on_stored: Callable[[WindowObservation], object] | None = None,
    ) -> None:
        """``on_stored`` sees exactly what is queued for storage (already filtered),
        e.g. to feed the screenshot-context history (M1.19)."""
        if pause is not None and clock is None:
            raise ValueError("a clock is required with a PauseControl")
        self._queue = queue
        self._privacy = privacy
        self._pause = pause
        self._clock = clock
        self._on_stored = on_stored
        self._lock = threading.Lock()
        self._was_paused = False

    def check_pause(self) -> bool:
        """Record a paused/unpaused marker if the state changed. Returns 'paused now'.

        Called on every ``record()``; the engine also calls it on its regular
        tick so a pause is noticed even when no window activity happens.
        """
        if self._pause is None or self._clock is None:
            return False
        paused = self._pause.is_paused()
        with self._lock:
            changed = paused != self._was_paused
            self._was_paused = paused
        if changed:
            event = ContextEvent.PAUSED if paused else ContextEvent.UNPAUSED
            self._submit(WindowObservation(ts=self._clock.now_ms(), event=event))
        return paused

    def record(self, obs: WindowObservation) -> Future[int] | None:
        """Gate, filter and queue ``obs``. Returns the future row id, or None if dropped."""
        if self.check_pause():
            return None
        return self._submit(self._privacy.apply(obs))

    def _submit(self, safe: WindowObservation) -> Future[int]:
        def insert(session: Session) -> int:
            row = ContextLogRow(
                ts=safe.ts,
                event=safe.event,
                process_name=safe.process_name,
                exe_path=safe.exe_path,
                pid=safe.pid,
                hwnd=safe.hwnd,
                window_title=safe.window_title,
                idle=safe.idle,
                excluded=safe.excluded,
            )
            session.add(row)
            session.flush()
            return row.id

        future = self._queue.submit(insert)
        if self._on_stored is not None:
            self._on_stored(safe)
        return future
