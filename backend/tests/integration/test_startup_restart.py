"""M1.15 'done when': engine stopped, files added, engine started.

A miniature engine — real watcher, download tracker and stability gate, a
snapshot "database" for files and the real ``engine_state`` table for the run
times — is started, stopped, the disk is changed, and it is started again.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from pathlib import Path

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from magnet.collectors.downloads import DownloadTracker
from magnet.collectors.file_watcher import FileEventProcessor, FileWatcher
from magnet.collectors.periodic import PeriodicThread
from magnet.collectors.rescan import SnapshotKnownFiles
from magnet.collectors.startup import CatchUpResult, catch_up
from magnet.core.clock import SystemClock
from magnet.core.observations import FileEventKind, FileObservation
from magnet.database.repositories import engine_state
from magnet.files.stability import StabilityGate, os_stat


def wait_for(cond: Callable[[], bool], timeout: float = 15.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.05)
    return cond()


class MiniEngine:
    def __init__(self, root: Path, db: Engine, known: SnapshotKnownFiles) -> None:
        self.root, self.db, self.known = root, db, known
        self.recorded: list[FileObservation] = []
        self.lock = threading.Lock()
        clock = SystemClock()
        self.clock = clock
        self.tracker = DownloadTracker()
        self.gate = StabilityGate(
            self._store, clock, is_pending=self.tracker.is_pending, interval_ms=200
        )
        self.proc = FileEventProcessor([root], self._after_watcher, clock, window_ms=300)
        self.watcher = FileWatcher(self.proc, [root], flush_interval_s=0.05)
        self.ticker = PeriodicThread(self.gate.tick, 0.05, name="tick")
        self.catch_up: CatchUpResult | None = None

    def _after_watcher(self, o: FileObservation) -> None:
        for x in self.tracker.process(o):
            self.gate.submit(x)

    def _store(self, o: FileObservation) -> None:
        with self.lock:
            self.recorded.append(o)
            if o.kind is FileEventKind.DELETED:
                self.known.files.pop(o.path, None)
            else:
                st = os_stat(o.dest_path or o.path)
                if st is not None:
                    self.known.files[o.dest_path or o.path] = st

    def start(self) -> MiniEngine:
        with Session(self.db) as s:
            last = engine_state.last_run_ms(s)
        self.watcher.start()  # watch first, so nothing slips between scan and watch
        self.ticker.start()
        self.catch_up = catch_up(
            [self.root],
            self.known,
            self.gate.submit,
            self.clock,
            last_run_ms=last,
            tracker=self.tracker,
        )
        with Session(self.db) as s, s.begin():
            engine_state.record_heartbeat(s, self.clock.now_ms())
        return self

    def stop(self) -> None:
        self.watcher.stop()
        self.ticker.stop()
        self.gate.flush()
        with Session(self.db) as s, s.begin():
            engine_state.record_clean_stop(s, self.clock.now_ms())

    def by_source(self, source: str) -> list[tuple[str, str]]:
        with self.lock:
            return sorted(
                (o.kind.value, Path(o.path).name) for o in self.recorded if o.source == source
            )


def test_engine_stopped_files_added_engine_started(tmp_path: Path, engine: Engine) -> None:
    root = tmp_path / "Downloads"
    root.mkdir()
    (root / "existing.pdf").write_bytes(b"%PDF old")
    known = SnapshotKnownFiles()

    # --- first ever start: existing files become the baseline, nothing else
    first = MiniEngine(root, engine, known).start()
    assert first.catch_up is not None and first.catch_up.first_run
    assert wait_for(lambda: first.by_source("baseline") == [("created", "existing.pdf")])
    (root / "live.txt").write_text("seen live", encoding="utf-8")
    assert wait_for(lambda: first.by_source("watcher") == [("created", "live.txt")])
    first.stop()

    # --- engine off: the user keeps working
    (root / "while-off.docx").write_bytes(b"PK\x03\x04 new")
    (root / "existing.pdf").write_bytes(b"%PDF edited while off - longer")
    (root / "live.txt").unlink()

    # --- engine starts again
    second = MiniEngine(root, engine, known).start()
    assert second.catch_up is not None and not second.catch_up.first_run
    assert wait_for(lambda: len(second.by_source("startup")) == 3)
    assert second.by_source("startup") == [
        ("created", "while-off.docx"),
        ("deleted", "live.txt"),
        ("modified", "existing.pdf"),
    ]
    assert second.by_source("baseline") == []  # no second baseline
    # and live watching works again after the catch-up
    (root / "after.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    assert wait_for(lambda: second.by_source("watcher") == [("created", "after.png")])
    second.stop()

    with Session(engine) as s:
        assert engine_state.stopped_cleanly(s)
