"""Gives every recorded file its fingerprint, slowly and in the background (M6.2).

A hash must be there before the file disappears, so it cannot wait until it is needed.
Once a minute this job hashes files that have none yet: first the files outside projects
(downloads, documents), the newest first, then project files. A changed file loses its
hash when the change is recorded, and gets a new one here.

It stays out of the way (spec §2.8): at background priority, for at most a second of CPU
time per round, not while the PC is busy or recording is paused, and with large files only
when nobody is at the PC (see ``files/hashing.py``). Excluded files are never read.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from magnet.core.background import CpuLoad, lower_thread_priority
from magnet.core.clock import Clock
from magnet.core.logging import get_logger
from magnet.database.models import HashKind
from magnet.database.repositories import files as repo
from magnet.database.write_queue import WriteQueue
from magnet.files.hashing import MB, Fingerprint, Interrupted, fingerprint, stays_open
from magnet.privacy.pause import PauseControl
from magnet.privacy.redaction import PrivacyFilter

log = get_logger(__name__)

HASH_INTERVAL_S = 60.0
CPU_S = 1.0  # per round: 1.7 % of one core while there is work (D18: under 2 %)
WALL_S = 20.0
BUSY = 0.5  # share of all cores in use since the last round
QUIET_MS = 60_000  # a file that still changes would be hashed again and again
AWAY_MS = 60_000  # nobody at the keyboard or mouse for so long
RETRY_MS = 3_600_000  # for a file that could not be read
BATCH = 50


@dataclass(slots=True)
class HashStats:
    hashed: int = 0
    waiting: int = 0  # files without a hash after the last round
    postponed: int = 0  # rounds left out because the PC was busy


class HashJob:
    def __init__(
        self,
        db: Engine,
        queue: WriteQueue,
        privacy: PrivacyFilter,
        clock: Clock,
        *,
        partial_over_mb: int = 512,
        pause: PauseControl | None = None,
        idle_ms: Callable[[], int] | None = None,
        load: Callable[[], float | None] | None = None,
        cpu_s: float = CPU_S,
        lower_priority: Callable[[], object] = lower_thread_priority,
    ) -> None:
        self._db = db
        self._queue = queue
        self._privacy = privacy
        self._clock = clock
        self._partial_over = partial_over_mb * MB
        self._pause = pause
        self._idle_ms = idle_ms
        self._load = load or CpuLoad().since_last
        self._cpu_s = cpu_s
        self._cancelled = threading.Event()
        self._lower_priority: Callable[[], object] | None = lower_priority
        self._later: dict[tuple[str, int, int], int] = {}  # could not be read -> when again
        self.behind = False  # there was more to do than time for it in the last round
        self.stats = HashStats()

    def cancel(self) -> None:
        """Stop soon, also in the middle of a large file."""
        self._cancelled.set()

    def run(self) -> int:
        """One round. Returns how many files got a hash."""
        if self._lower_priority is not None:  # once: the job has its own thread
            self._lower_priority()
            self._lower_priority = None
        if self._pause is not None and self._pause.is_paused():
            return 0
        load = self._load()
        if load is not None and load >= BUSY:
            self.stats.postponed += 1
            return 0
        now = self._clock.now_ms()
        self._later = {k: again for k, again in self._later.items() if again > now}
        with Session(self._db) as session:
            todo = repo.without_hash(session, seen_before=now - QUIET_MS)
        todo = [f for f in todo if self._privacy.path_allowed(f.path)]
        hashed = self._hash(todo, now)
        self.stats.waiting = len(todo) - hashed
        return hashed

    def _hash(self, todo: list[repo.Unhashed], now: int) -> int:
        cpu_until, wall_until = time.thread_time() + self._cpu_s, time.monotonic() + WALL_S
        done: list[tuple[repo.Unhashed, str, HashKind]] = []
        total = 0
        self.behind = False
        for file in todo:
            if self._cancelled.is_set():
                break
            if time.thread_time() >= cpu_until or time.monotonic() >= wall_until:
                self.behind = True
                break
            key = (file.path_key, file.size, file.modified_ms)
            if key in self._later:
                continue
            if self._interrupted(file):
                continue
            try:
                found = self._fingerprint(file)
            except Interrupted:
                continue
            if found is None:
                self._later[key] = now + RETRY_MS
                continue
            kind = HashKind.PARTIAL if found.partial else HashKind.FULL
            done.append((file, found.sha256, kind))
            if len(done) >= BATCH:
                total += self._store(done)
                done = []
        return total + (self._store(done) if done else 0)

    def _fingerprint(self, file: repo.Unhashed) -> Fingerprint | None:
        return fingerprint(
            file.path,
            file.size,
            file.modified_ms,
            partial_over=self._partial_over,
            cancelled=lambda: self._interrupted(file),
        )

    def _interrupted(self, file: repo.Unhashed) -> bool:
        """A large file is not started, and stops at once, when somebody is at the PC."""
        if self._cancelled.is_set():
            return True
        nobody_here = self._idle_ms is not None and self._idle_ms() >= AWAY_MS
        return stays_open(file.size, self._partial_over) and not nobody_here

    def _store(self, done: list[tuple[repo.Unhashed, str, HashKind]]) -> int:
        stored = self._queue.call(lambda session: repo.set_hashes(session, done))
        self.stats.hashed += stored
        return stored
