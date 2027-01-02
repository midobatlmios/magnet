"""Reads the text of files in the folders the user turned on, in the background (M7.6, D71).

Once a minute it looks for files without text: the newest first, and long scans a few pages
at a time, after everything else. What was tried is remembered in ``text.db`` also when
there was no text or the file could not be read, so no file is read twice for nothing.

It stays out of the way (P11): it may use ``CPU_SHARE`` of one core on average, counting the
processes that do the reading. A file that takes long is paid for with a longer wait. It
does not start while the PC is busy, recording is paused, or the hashes are behind.

Whether a file may be read is asked right before it is opened and again when its text is
stored. While no folder is on, nothing is looked at and no process runs.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from magnet.core.background import CpuLoad, lower_thread_priority
from magnet.core.clock import Clock
from magnet.core.logging import get_logger
from magnet.database.repositories import files as repo
from magnet.files.identity import real_path
from magnet.privacy.pause import PauseControl
from magnet.text.documents import DocumentText, Problem, Unreadable
from magnet.text.permission import Refusal, TextAccess, TextKind, kind_of
from magnet.text.reader import TextReader
from magnet.text.store import Entry, FileText, TextStore

log = get_logger(__name__)

READ_INTERVAL_S = 60.0
CPU_SHARE = 0.015  # of one core (D18: everything together stays under 2 %)
SAVED_S = 1.0  # CPU time that can be saved up
WALL_S = 20.0  # no new file after this long in one round
BUSY = 0.5  # share of all cores in use since the last round
QUIET_MS = 60_000  # a file that still changes would be read again and again
LOOK_MS = 600_000  # a look at all files; in between only at those seen lately
LATE_MS = 300_000  # a file can be recorded some time after it was seen
AGAIN_MS = (3_600_000, 86_400_000)  # after the first and the second failure; then no more
PAGES = 5  # of a scan at a time: about 4 s of CPU


@dataclass(slots=True)
class TextStats:
    folders: int = 0  # that are on
    read: int = 0  # files that were read, with or without text in them
    waiting: int = 0
    unreadable: int = 0  # damaged, with a password, too large …
    postponed: int = 0  # rounds left out because the PC was busy
    not_working: bool = False  # a reading process does not start, or cannot read pictures


@dataclass(frozen=True, slots=True)
class _Waiting:
    file: repo.PresentFile
    pages: tuple[int, ...] = ()  # of a scan, still to be read
    tries: int = 0

    @property
    def turn(self) -> tuple[bool, int, int]:
        return bool(self.pages or self.tries), -self.file.first_seen_ms, -self.file.id


class TextJob:
    def __init__(
        self,
        db: Engine,
        store: TextStore,
        access: TextAccess,
        pause: PauseControl,
        clock: Clock,
        *,
        reader: TextReader | None = None,
        load: Callable[[], float | None] | None = None,
        others_first: Callable[[], bool] = lambda: False,
        lower_priority: Callable[[], object] = lower_thread_priority,
        timer: Callable[[], float] = time.monotonic,
    ) -> None:
        self._db = db
        self._store = store
        self._access = access
        self._pause = pause
        self._clock = clock
        self._reader = reader or TextReader()
        self._load = load or CpuLoad().since_last
        self._others_first = others_first
        self._lower_priority: Callable[[], object] | None = lower_priority
        self._timer = timer
        self._cancelled = threading.Event()
        self._saved = SAVED_S
        self._paid = self._used()
        self._last_round = timer()
        self._rules: object = None
        self._looked_ms = 0  # at all files
        self._seen_ms = 0  # files seen before this are known
        self._known: dict[str, Entry] = {}
        self._todo: dict[str, _Waiting] = {}
        self._rest_until = 0  # a process does not start
        self._no_pictures = False  # until the next start of Magnet
        self.stats = TextStats()

    def cancel(self) -> None:
        """Stop now, also in the middle of a file."""
        self._cancelled.set()
        self._reader.cancel()

    def close(self) -> None:
        self._reader.close()

    def run(self) -> int:
        """One round. Returns how many files were read."""
        if self._lower_priority is not None:  # once: the job has its own thread
            self._lower_priority()
            self._lower_priority = None
        folders = self._access.folders_on()
        self.stats.folders = len(folders)
        if not folders or self._pause.is_paused():
            if not folders:
                self._todo, self._known, self._rules = {}, {}, None
                self._count()
            self._reader.close()
            return 0
        self._earn()
        now = self._clock.now_ms()
        load = self._load()
        if load is not None and load >= BUSY:
            self.stats.postponed += 1
            return 0
        if self._saved <= 0 or now < self._rest_until or self._others_first():
            return 0
        self._look(folders, now)
        done = self._work()
        self._pay()
        self._count()
        if not self._todo or self._rest_until > now:
            self._reader.close()  # they take about 100 MB
        return done

    # ------------------------------------------------------------ the budget

    def _used(self) -> float:
        return time.thread_time() + self._reader.cpu_s()

    def _earn(self) -> None:
        now = self._timer()
        self._saved = min(SAVED_S, self._saved + CPU_SHARE * (now - self._last_round))
        self._last_round = now

    def _pay(self) -> None:
        used = self._used()
        self._saved -= used - self._paid
        self._paid = used

    # ------------------------------------------------------------ what is to do

    def _look(self, folders: tuple[str, ...], now: int) -> None:
        rules = self._access.rules
        if rules != self._rules or not 0 <= now - self._looked_ms < LOOK_MS:
            self._rules, self._looked_ms, self._seen_ms = rules, now, 0
            self._known = {e.file: e for e in self._store.entries()}
            self._todo = {}
        since, until = self._seen_ms, now - QUIET_MS
        with Session(self._db) as session:
            found = repo.present_in(session, folders, since, until)
        self._seen_ms = max(0, until - LATE_MS)
        for file in found:
            entry = self._known.get(file.public_id)
            if entry is None or (entry.size, entry.modified) != (file.size, file.modified_ms):
                one = _Waiting(file)
            elif entry.again_at is None or entry.again_at > now:
                continue  # nearly all of them, so this comes first
            else:
                one = _Waiting(file, entry.pages, entry.tries)
            kind = kind_of(file.path)
            if kind is None or self._access.left_out(file.public_id):
                continue
            if not self._access.allowed(file.path):
                continue
            if not (self._no_pictures and (one.pages or kind is TextKind.PICTURE)):
                self._todo[file.public_id] = one

    def _count(self) -> None:
        self.stats.waiting = len(self._todo)
        self.stats.read = sum(e.why is None for e in self._known.values())
        self.stats.unreadable = len(self._known) - self.stats.read
        self.stats.not_working = self._no_pictures or self._rest_until > 0

    # ------------------------------------------------------------ reading

    def _work(self) -> int:
        until, done = self._timer() + WALL_S, 0
        for one in sorted(self._todo.values(), key=lambda w: w.turn):
            self._pay()
            if self._cancelled.is_set() or self._saved <= 0 or self._timer() >= until:
                break
            if self._no_pictures and (one.pages or kind_of(one.file.path) is TextKind.PICTURE):
                del self._todo[one.file.public_id]
                continue
            refusal = self._access.refusal(one.file.path)
            if refusal is Refusal.PAUSED:
                break
            left_out = self._access.left_out(one.file.public_id)
            if refusal is not None or left_out or not _as_recorded(one.file):
                del self._todo[one.file.public_id]  # the next look finds what became of it
                continue
            try:
                self._keep(one, self._read(one))
                self._rest_until = 0
                done += 1
            except Unreadable as exc:
                if self._cancelled.is_set() or not self._failed(one, exc.problem):
                    break
        return done

    def _read(self, one: _Waiting) -> DocumentText:
        kind = kind_of(one.file.path)
        assert kind is not None  # noqa: S101 - asked in _look
        if not one.pages:
            return self._reader.read(one.file.path, kind)
        now, later = one.pages[:PAGES], one.pages[PAGES:]
        found = self._reader.read_pages(one.file.path, now)
        if found.scanned == now:
            raise Unreadable(Problem.TOO_SLOW)  # not one page in all that time
        before = self._store.body(one.file.public_id) or ""
        cut = found.cut or self._known[one.file.public_id].cut
        return DocumentText(f"{before}\n{found.body}", cut, found.scanned + later)

    def _keep(self, one: _Waiting, found: DocumentText) -> None:
        # No try is counted for pages that were only not reached yet.
        again = self._clock.now_ms() if found.scanned else None
        self._put(one, FileText(
            *self._facts(one), found.body, found.cut, None, 0, again, found.scanned
        ))  # fmt: skip

    def _failed(self, one: _Waiting, problem: Problem) -> bool:
        """False: not this file is the problem; stop for now."""
        now = self._clock.now_ms()
        if problem is Problem.NOT_STARTED:
            self._rest_until = now + AGAIN_MS[0]
            return False
        if problem is Problem.NO_RECOGNISER:
            log.warning("this Windows cannot read text in pictures")
            self._no_pictures = True
            del self._todo[one.file.public_id]
            return True
        retry = problem.again and one.tries < len(AGAIN_MS)
        again = now + AGAIN_MS[one.tries] if retry else None
        # The text of the pages before stays.
        body = self._store.body(one.file.public_id) or "" if one.pages else ""
        why = None if body else problem.value
        pages = one.pages if retry else ()
        text = FileText(*self._facts(one), body, bool(body), why, one.tries + 1, again, pages)
        self._put(one, text)
        return True

    @staticmethod
    def _facts(one: _Waiting) -> tuple[int, str, str, int, int]:
        file = one.file
        return (
            file.id,
            file.public_id,
            real_path(file.path) or file.path,
            file.size,
            file.modified_ms,
        )

    def _put(self, one: _Waiting, text: FileText) -> None:
        def still() -> bool:
            return (
                self._access.refusal(one.file.path) is None
                and not self._access.left_out(one.file.public_id)
                and _as_recorded(one.file)
            )

        del self._todo[text.file]
        if not self._store.put(text, self._clock.now_ms(), only_if=still):
            return  # turned off, excluded, paused or changed while it was read
        self._known[text.file] = Entry(
            text.row, text.file, text.place, text.size, text.modified, None,
            text.cut, text.why, text.tries, text.again_at, text.pages,
        )  # fmt: skip
        if text.pages and not text.tries:
            self._todo[text.file] = replace(one, pages=text.pages, tries=0)


def _as_recorded(file: repo.PresentFile) -> bool:
    try:
        st = Path(file.path).stat()
    except OSError:
        return False
    return (st.st_size, st.st_mtime_ns // 1_000_000) == (file.size, file.modified_ms)
