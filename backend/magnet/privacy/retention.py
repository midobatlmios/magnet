"""Title retention (spec §10, architecture D2/D2a): raw window titles live 30 days.

After ``title_retention_days`` (default 30) every stored window title is cleared:

- ``context_log.window_title`` → NULL and ``title_redacted = 1``. Process name,
  times and flags stay, so sessions and timing still work on old data.
- the window title kept with a screenshot's context (M1.19) in
  ``file_origins.raw_json`` → ``window_title: null``, ``title_redacted: true``.
  Its age is the time the context was taken (``context_at_ms``), falling back to
  the file's arrival time for rows written before that field existed.

- titles inside stored decisions (``attributions.candidates_json``, M3.11), aged by
  the decision's ``context_as_of``; ``has_titles`` is cleared so each row is visited once.

- the title in the search index (``file_search.title``, M4.1), aged by when it was seen
  (``title_at``). A trigger removes it from the full-text table in the same step, and
  that table is set to erase what it removes (``secure-delete``, migration 0010).

Cleared means gone from the file too: the connection runs with
``secure_delete=ON`` (freed bytes are zeroed, see ``database/engine.py``) and
after a run that changed rows the WAL is checkpointed and truncated, so old page
images holding the title do not linger in ``magnet.db-wal``.

All writes go through the single writer, in small batches so the job never holds
the write lock long enough to delay live observations.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from sqlalchemy import Engine, and_, case, func, select, update
from sqlalchemy.orm import Session

from magnet.attribution.explanations import redact_titles
from magnet.core.clock import Clock
from magnet.core.logging import get_logger
from magnet.database.models import (
    AttributionRow,
    ContextLogRow,
    FileOriginRow,
    FileRow,
    FileSearchRow,
    OriginSource,
)
from magnet.database.write_queue import WriteQueue

log = get_logger(__name__)

DAY_MS = 86_400_000
BATCH_SIZE = 2_000
# Hourly is plenty: a title is cleared at most an hour after it turns 30 days old.
RETENTION_INTERVAL_S = 3_600.0


def cutoff_ms(now_ms: int, retention_days: int) -> int:
    """Titles observed strictly before this time are past retention."""
    if retention_days < 1:
        raise ValueError("retention_days must be at least 1")
    return now_ms - retention_days * DAY_MS


@dataclass(frozen=True)
class RetentionResult:
    context_titles: int = 0
    screenshot_titles: int = 0
    decision_titles: int = 0  # stored decisions that held titles
    search_titles: int = 0

    @property
    def counts(self) -> tuple[int, ...]:
        return (
            self.context_titles,
            self.screenshot_titles,
            self.decision_titles,
            self.search_titles,
        )

    @property
    def total(self) -> int:
        return sum(self.counts)

    def __add__(self, other: RetentionResult) -> RetentionResult:
        return RetentionResult(*map(sum, zip(self.counts, other.counts, strict=True)))


def _redact_context(session: Session, cutoff: int, limit: int) -> int:
    # Served by the partial index ix_context_log_titled_ts: only rows that still
    # hold a title are visited, however long the log grows.
    ids = select(ContextLogRow.id).where(
        ContextLogRow.ts < cutoff, ContextLogRow.window_title.is_not(None)
    )
    result = session.execute(
        update(ContextLogRow)
        .where(ContextLogRow.id.in_(ids.limit(limit).scalar_subquery()))
        .values(window_title=None, title_redacted=True)
        .execution_options(synchronize_session=False)
    )
    return int(result.rowcount)  # type: ignore[attr-defined]


def _redact_screenshots(session: Session, cutoff: int, limit: int) -> int:
    raw = FileOriginRow.raw_json
    title = func.json_extract(raw, "$.window_title")
    taken_at = func.coalesce(func.json_extract(raw, "$.context_at_ms"), FileRow.first_seen_at)
    # CASE, not OR: SQLite evaluates CASE branches lazily, and json_extract raises
    # on malformed JSON — one corrupt row must not stop the job for good. Corrupt
    # raw data is aged by arrival and dropped once past retention.
    expired = case(
        (func.json_valid(raw) == 1, and_(title.is_not(None), taken_at < cutoff)),
        else_=FileRow.first_seen_at < cutoff,
    )
    rows = session.execute(
        select(FileOriginRow.id, FileOriginRow.raw_json)
        .join(FileRow, FileRow.id == FileOriginRow.file_id)
        .where(
            FileOriginRow.source == OriginSource.SCREENSHOT,
            raw.is_not(None),
            expired,
        )
        .limit(limit)
    ).all()
    for origin_id, raw_json in rows:
        try:
            data = json.loads(raw_json or "")
        except ValueError:  # corrupt: drop it rather than keep a title past retention
            data = None
        if isinstance(data, dict):
            data["window_title"] = None
            data["title_redacted"] = True
            new: str | None = json.dumps(data, ensure_ascii=False, sort_keys=True)
        else:
            new = None
        session.execute(
            update(FileOriginRow).where(FileOriginRow.id == origin_id).values(raw_json=new)
        )
    return len(rows)


def _redact_decisions(session: Session, cutoff: int, limit: int) -> int:
    # Served by the partial index ix_attributions_titled.
    rows = session.execute(
        select(AttributionRow.id, AttributionRow.candidates_json)
        .where(AttributionRow.has_titles.is_(True), AttributionRow.context_as_of < cutoff)
        .limit(limit)
    ).all()
    for attribution_id, text in rows:
        try:
            cleared, _n = redact_titles(text)
        except (ValueError, TypeError, AttributeError):
            # Unreadable: keep the row (append-only), but not what it might hold.
            cleared = json.dumps({"format": None, "unreadable": True})
        session.execute(
            update(AttributionRow)
            .where(AttributionRow.id == attribution_id)
            .values(candidates_json=cleared, has_titles=False)
        )
    return len(rows)


def _redact_search(session: Session, cutoff: int, limit: int) -> int:
    # Served by the partial index ix_file_search_titled.
    ids = select(FileSearchRow.file_id).where(
        FileSearchRow.title.is_not(None), FileSearchRow.title_at < cutoff
    )
    result = session.execute(
        update(FileSearchRow)
        .where(FileSearchRow.file_id.in_(ids.limit(limit).scalar_subquery()))
        .values(title=None, title_at=None)
        .execution_options(synchronize_session=False)
    )
    return int(result.rowcount)  # type: ignore[attr-defined]


def redact_batch(session: Session, cutoff: int, limit: int = BATCH_SIZE) -> RetentionResult:
    """Clear up to ``limit`` expired titles of each kind. Call until ``total`` is 0."""
    return RetentionResult(
        context_titles=_redact_context(session, cutoff, limit),
        screenshot_titles=_redact_screenshots(session, cutoff, limit),
        decision_titles=_redact_decisions(session, cutoff, limit),
        search_titles=_redact_search(session, cutoff, limit),
    )


class RetentionJob:
    """Runs the retention pass through the write queue (at start, then hourly)."""

    def __init__(
        self,
        queue: WriteQueue,
        clock: Clock,
        retention_days: int,
        *,
        db: Engine | None = None,
        batch_size: int = BATCH_SIZE,
    ) -> None:
        cutoff_ms(0, retention_days)  # validate early
        self._queue = queue
        self._clock = clock
        self._days = retention_days
        self._db = db
        self._batch = batch_size
        self.last_result: RetentionResult | None = None
        self.last_run_ms: int | None = None

    def run(self) -> RetentionResult:
        now = self._clock.now_ms()
        cutoff = cutoff_ms(now, self._days)
        total = RetentionResult()
        while True:
            step = self._queue.call(lambda s: redact_batch(s, cutoff, self._batch))
            total += step
            if max(step.counts) < self._batch:
                break
        if total.total and self._db is not None:
            self._truncate_wal(self._db)
        self.last_result, self.last_run_ms = total, now
        log.info(
            "title retention pass",
            extra={
                "context_titles": total.context_titles,
                "screenshot_titles": total.screenshot_titles,
                "decision_titles": total.decision_titles,
                "search_titles": total.search_titles,
            },
        )
        return total

    @staticmethod
    def _truncate_wal(db: Engine) -> None:
        """Best effort: fold the WAL into the main file and empty it.

        Busy readers can make it partial; the next run that changes rows tries again,
        and SQLite overwrites the WAL from the start after any full checkpoint.
        """
        try:
            # Raw connection: no transaction around it (a checkpoint cannot run in one).
            raw = db.raw_connection()
            try:
                raw.cursor().execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
            finally:
                raw.close()
        except Exception:
            log.exception("wal checkpoint after retention failed")
