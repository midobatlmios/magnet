"""Where window/idle collectors hand off observations.

The sink is the only path from a collector to storage, and it always runs the
privacy filter first: nothing un-filtered can reach the write queue (spec §10
"applied before anything is stored").
"""

from __future__ import annotations

from concurrent.futures import Future

from sqlalchemy.orm import Session

from magnet.core.observations import WindowObservation
from magnet.database.models import ContextLogRow
from magnet.database.write_queue import WriteQueue
from magnet.privacy.redaction import PrivacyFilter


class ContextSink:
    def __init__(self, queue: WriteQueue, privacy: PrivacyFilter) -> None:
        self._queue = queue
        self._privacy = privacy

    def record(self, obs: WindowObservation) -> Future[int]:
        """Filter ``obs`` and queue it for storage. Returns the future row id."""
        safe = self._privacy.apply(obs)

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

        return self._queue.submit(insert)
