"""Looks after the database file (spec §9; roadmap M6.5, D59).

At each start a quick check, once a week a full one, and once a day a copy
(``database/backups.py``). All of it reads beside the writer and takes well under a second.

If the database is damaged, Magnet says so and goes on recording: what happens now cannot
be recorded later, and going back to a copy is the user's decision (``magnet db restore``).
Until then no copy is made and none is removed.

**What the user asked for also counts for the copies.** Window titles that are past their
days are cleared in them too, and deleting the history deletes them.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from magnet.core.clock import Clock
from magnet.core.logging import get_logger
from magnet.database import backups
from magnet.database.backups import DamagedError, backup_dir
from magnet.database.repositories import engine_state
from magnet.database.write_queue import WriteQueue
from magnet.privacy.retention import BATCH_SIZE, cutoff_ms, redact_batch

log = get_logger(__name__)

SAFETY_INTERVAL_S = 3_600.0
FULL_CHECK_MS = 7 * 86_400_000


@dataclass(slots=True)
class SafetyStats:
    problem: str | None = None  # what is damaged in the database
    checked_ms: int | None = None
    kept: int = 0
    newest: str | None = None  # the day
    bytes: int = 0
    errors: int = 0  # in the last round
    last_error: str | None = None


class SafetyJob:
    def __init__(
        self,
        db: Engine,
        queue: WriteQueue,
        clock: Clock,
        data_dir: Path,
        db_path: Path,
        title_days: Callable[[], int],
    ) -> None:
        self._db = db
        self._queue = queue
        self._clock = clock
        self._db_path = db_path
        self._title_days = title_days
        self._lock = threading.Lock()  # a copy must not be made while they are deleted
        self.folder = backup_dir(data_dir)
        self.stats = SafetyStats()

    def run(self) -> None:
        """At the start, then every hour: each step does nothing until it is due."""
        with self._lock:
            self._round(self._check, self._forget_copies, self._copy, self._clear_titles)

    def clear_titles(self) -> None:
        """Now, because the user keeps them for fewer days."""
        with self._lock:
            self._round(self._clear_titles)

    def start_over(self) -> None:
        """The history was deleted: delete the copies, and make one of what is left."""
        with self._lock:
            self._delete_copies()
            self._round(self._copy)

    def _round(self, *steps: Callable[[], None]) -> None:
        errors, last = 0, None
        for step in steps:
            try:
                step()
            except Exception as exc:  # the other steps matter all the same
                errors, last = errors + 1, f"{type(exc).__name__}: {exc}"
                log.exception("looking after the database failed", extra={"step": step.__name__})
        kept = backups.backups(self.folder)
        self.stats.errors, self.stats.last_error = errors, last
        self.stats.kept = len(kept)
        self.stats.newest = kept[-1].day.isoformat() if kept else None
        self.stats.bytes = sum(b.size for b in kept)

    # ------------------------------------------------------------ the steps

    def _check(self) -> None:
        now = self._clock.now_ms()
        with Session(self._db) as session:
            last = engine_state.last_full_check_ms(session)
        full = last is None or not 0 <= now - last < FULL_CHECK_MS
        if not full and self.stats.checked_ms is not None:
            return
        problem = backups.check(self._db_path, full=full)
        self.stats.checked_ms = now
        self._found(problem)
        if full and problem is None:  # one that fails is not noted: the next round repeats it
            self._queue.call(lambda s: engine_state.record_full_check(s, now))

    def _forget_copies(self) -> None:
        """The history was deleted, but Magnet ended before the copies were, or one of them
        was in use."""
        with Session(self._db) as session:
            left = engine_state.get(session, engine_state.FORGET_COPIES)
        if left is not None:
            self._delete_copies()

    def _delete_copies(self) -> None:
        backups.delete_all(self.folder)
        self._queue.call(lambda s: engine_state.drop(s, engine_state.FORGET_COPIES))

    def _copy(self) -> None:
        now = self._clock.now_ms()
        today = backups.day_of(now)
        if self.stats.problem is not None or any(
            b.day == today for b in backups.backups(self.folder)
        ):
            return
        try:
            made = backups.create(self._db_path, self.folder, now)
        except DamagedError as exc:
            self._found(exc.problem)
            return
        backups.tidy(self.folder, now)
        log.info("database backup made", extra={"bytes": made.size})

    def _clear_titles(self) -> None:
        cutoff = cutoff_ms(self._clock.now_ms(), self._title_days())
        for backup in backups.backups(self.folder):
            copy = backups.open_copy(backup.path)
            try:
                full = True
                while full:
                    with Session(copy) as session, session.begin():
                        full = max(redact_batch(session, cutoff).counts) >= BATCH_SIZE
            finally:
                copy.dispose()

    def _found(self, problem: str | None) -> None:
        if problem is not None and self.stats.problem is None:
            log.error("the database is damaged", extra={"problem": problem})
        self.stats.problem = problem
