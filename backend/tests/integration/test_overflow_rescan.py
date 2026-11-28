"""M1.14: a lost-events notification from the real watcher triggers a rescan that
finds files the watcher never reported."""

from __future__ import annotations

import threading
import time
from pathlib import Path

from watchdog.events import EventsLostEvent

from magnet.collectors.file_watcher import FileEventProcessor, FileWatcher
from magnet.collectors.rescan import Rescanner, SnapshotKnownFiles
from magnet.core.clock import SystemClock
from magnet.core.observations import FileObservation


def test_overflow_notification_leads_to_rescan(tmp_path: Path) -> None:
    root = tmp_path / "Downloads"
    root.mkdir()
    out: list[FileObservation] = []
    lock = threading.Lock()

    def emit(o: FileObservation) -> None:
        with lock:
            out.append(o)

    clock = SystemClock()
    rescanner = Rescanner([root], SnapshotKnownFiles(), emit, clock).start()
    proc = FileEventProcessor([root], emit, clock, window_ms=300)
    watcher = FileWatcher(
        proc, [root], flush_interval_s=0.05, on_events_lost=rescanner.on_events_lost
    )
    # Files that exist before the watcher starts are never reported by it —
    # exactly like events lost in an overflow.
    for i in range(25):
        (root / f"lost{i}.pdf").write_bytes(b"%PDF")
    watcher.start()
    try:
        time.sleep(0.5)
        with lock:
            assert out == []  # the watcher saw nothing
        # Windows reports an overflow the way watchdog delivers it:
        watcher.handler.dispatch(EventsLostEvent(str(root), is_directory=True))
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            with lock:
                if len(out) >= 25:
                    break
            time.sleep(0.05)
    finally:
        watcher.stop()
        rescanner.stop()
    with lock:
        names = sorted(Path(o.path).name for o in out)
        sources = {o.source for o in out}
    assert names == sorted(f"lost{i}.pdf" for i in range(25))
    assert sources == {"rescan"}
    assert proc.health.overflows == 1 and rescanner.stats.overflows == 1
