"""M1.9 on a real disk: the watchdog observer over a temp folder."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from magnet.collectors.file_watcher import FileEventProcessor, FileWatcher
from magnet.core.clock import SystemClock
from magnet.core.observations import FileEventKind, FileObservation

WINDOW_MS = 300


class Recorder:
    def __init__(self) -> None:
        self.items: list[FileObservation] = []
        self.rescans: list[str] = []
        self.lock = threading.Lock()

    def emit(self, o: FileObservation) -> None:
        with self.lock:
            self.items.append(o)

    def rescan(self, subtree: str) -> None:
        with self.lock:
            self.rescans.append(subtree)

    def snapshot(self) -> list[FileObservation]:
        with self.lock:
            return list(self.items)


def wait_for(cond: Callable[[], bool], timeout: float = 10.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.05)
    return cond()


@pytest.fixture
def root(tmp_path: Path) -> Path:
    r = tmp_path / "Desktop"
    r.mkdir()
    return r


@pytest.fixture
def rec() -> Recorder:
    return Recorder()


@pytest.fixture
def watcher(root: Path, rec: Recorder) -> Iterator[FileWatcher]:
    proc = FileEventProcessor(
        [root], rec.emit, SystemClock(), window_ms=WINDOW_MS, request_rescan=rec.rescan
    )
    w = FileWatcher(proc, [root], flush_interval_s=0.05).start()
    time.sleep(0.3)  # let ReadDirectoryChangesW arm
    yield w
    w.stop()


def kinds_for(rec: Recorder, path: Path) -> list[FileEventKind]:
    s = str(path).casefold()
    return [
        o.kind
        for o in rec.snapshot()
        if o.path.casefold() == s or (o.dest_path or "").casefold() == s
    ]


def test_create_modify_rename_delete(watcher: FileWatcher, root: Path, rec: Recorder) -> None:
    a = root / "report.txt"
    before = int(time.time() * 1000)
    a.write_text("v1", encoding="utf-8")
    assert wait_for(lambda: FileEventKind.CREATED in kinds_for(rec, a))
    created = next(o for o in rec.snapshot() if o.kind is FileEventKind.CREATED)
    assert before - 50 <= created.ts <= int(time.time() * 1000)  # arrival time, not flush time

    # Windows leaves out the message for a quick change about once in 100 times (measured in
    # M6.9). The next change is reported again, and the rescan finds what was missed.
    def edited(text: str) -> bool:
        with a.open("a", encoding="utf-8") as fh:
            fh.write(text)
        return wait_for(lambda: FileEventKind.MODIFIED in kinds_for(rec, a), 3)

    assert any(edited(text) for text in (" v2", " v3", " v4"))

    b = root / "report-final.txt"
    a.rename(b)
    assert wait_for(lambda: FileEventKind.MOVED in kinds_for(rec, b))
    moved = next(o for o in rec.snapshot() if o.kind is FileEventKind.MOVED)
    assert moved.path.casefold() == str(a).casefold()

    b.unlink()
    assert wait_for(lambda: FileEventKind.DELETED in kinds_for(rec, b))


def test_nested_file_and_unicode(watcher: FileWatcher, root: Path, rec: Recorder) -> None:
    folder = root / "Technique RÃ©sistances Maroc" / "plans"
    folder.mkdir(parents=True)
    f = folder / "schÃ©ma Ã©lectrique.png"
    f.write_bytes(b"\x89PNG")
    assert wait_for(lambda: FileEventKind.CREATED in kinds_for(rec, f))
    assert not any(o.path.casefold() == str(folder).casefold() for o in rec.snapshot())


def test_move_into_subfolder(watcher: FileWatcher, root: Path, rec: Recorder) -> None:
    f = root / "a.pdf"
    f.write_bytes(b"%PDF")
    sub = root / "Client"
    sub.mkdir()
    assert wait_for(lambda: FileEventKind.CREATED in kinds_for(rec, f))
    g = sub / "a.pdf"
    f.rename(g)
    # Windows reports a cross-folder move as moved, or as deleted + created.
    assert wait_for(
        lambda: (
            FileEventKind.MOVED in kinds_for(rec, g) or FileEventKind.CREATED in kinds_for(rec, g)
        )
    )


def test_skip_list_folders_ignored(watcher: FileWatcher, root: Path, rec: Recorder) -> None:
    nm = root / "project" / "node_modules" / "pkg"
    nm.mkdir(parents=True)
    for i in range(5):
        (nm / f"{i}.js").write_text("x", encoding="utf-8")
    (root / "project" / ".git").mkdir()
    (root / "project" / ".git" / "HEAD").write_text("ref", encoding="utf-8")
    marker = root / "marker.txt"
    marker.write_text("done", encoding="utf-8")  # arrives after the noise
    assert wait_for(lambda: FileEventKind.CREATED in kinds_for(rec, marker))
    time.sleep(WINDOW_MS / 1000 * 2)
    paths = [o.path.casefold() for o in rec.snapshot()]
    assert not any("node_modules" in x or "\\.git\\" in x for x in paths)


def test_real_500_file_burst(watcher: FileWatcher, root: Path, rec: Recorder) -> None:
    project = root / "project"
    (project / "src").mkdir(parents=True)
    for i in range(500):
        (project / "src" / f"f{i}.ts").write_text("x", encoding="utf-8")
    assert wait_for(lambda: rec.rescans == [str(project)], timeout=15)
    in_project = [o for o in rec.snapshot() if str(project).casefold() in o.path.casefold()]
    bursts = [o for o in in_project if o.kind is FileEventKind.BURST]
    assert len(bursts) == 1, [o.kind for o in in_project][:10]
    assert in_project == bursts  # no individual events leaked
    assert bursts[0].count >= 500  # every file, at least once


def test_stop_flushes_held_events(root: Path, rec: Recorder) -> None:
    proc = FileEventProcessor([root], rec.emit, SystemClock(), window_ms=60_000)
    w = FileWatcher(proc, [root], flush_interval_s=0.05).start()
    time.sleep(0.3)
    f = root / "late.txt"
    f.write_text("x", encoding="utf-8")
    assert wait_for(lambda: proc.health.received > 0)
    w.stop()  # long window, but stop releases what is held
    assert FileEventKind.CREATED in kinds_for(rec, f)
    assert not w.is_alive
