"""M1.10 on a real disk: browser-style downloads through the real watcher + tracker."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from magnet.collectors.downloads import DownloadTracker
from magnet.collectors.file_watcher import FileEventProcessor, FileWatcher
from magnet.core.clock import SystemClock
from magnet.core.observations import FileEventKind, FileObservation


class Pipe:
    def __init__(self) -> None:
        self.tracker = DownloadTracker()
        self.out: list[FileObservation] = []
        self.lock = threading.Lock()

    def emit(self, o: FileObservation) -> None:
        produced = self.tracker.process(o)
        with self.lock:
            self.out.extend(produced)

    def items(self) -> list[FileObservation]:
        with self.lock:
            return list(self.out)


def wait_for(cond: Callable[[], bool], timeout: float = 10.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.05)
    return cond()


@pytest.fixture
def downloads(tmp_path: Path) -> Path:
    d = tmp_path / "Downloads"
    d.mkdir()
    return d


@pytest.fixture
def pipe(downloads: Path) -> Iterator[Pipe]:
    p = Pipe()
    proc = FileEventProcessor([downloads], p.emit, SystemClock(), window_ms=300)
    w = FileWatcher(proc, [downloads], flush_interval_s=0.05).start()
    time.sleep(0.3)
    yield p
    w.stop()


def paths(p: Pipe) -> list[str]:
    return [Path(o.path).name for o in p.items()]


def test_firefox_style_download(pipe: Pipe, downloads: Path) -> None:
    final = downloads / "report.pdf"
    part = downloads / "report.pdf.part"
    t_start = int(time.time() * 1000)
    final.write_bytes(b"")  # empty placeholder
    with part.open("wb") as fh:
        for _ in range(10):
            fh.write(b"x" * 10_000)
            fh.flush()
            time.sleep(0.05)
    assert wait_for(lambda: pipe.tracker.is_pending(str(final)))
    part.replace(final)  # completion: .part overwrites the placeholder
    assert wait_for(lambda: pipe.tracker.stats.completed == 1)
    time.sleep(0.6)
    done = [o for o in pipe.items() if o.temp_path is not None]
    assert len(done) == 1
    assert Path(done[0].path).name == "report.pdf"
    assert t_start - 50 <= done[0].ts <= t_start + 600  # ≈ download start
    assert not any(n.endswith(".part") for n in paths(pipe))  # temp never surfaced
    assert final.read_bytes() == b"x" * 100_000


def test_chromium_style_download(pipe: Pipe, downloads: Path) -> None:
    unconfirmed = downloads / "Unconfirmed 99821.crdownload"
    named = downloads / "invoice.pdf.crdownload"
    final = downloads / "invoice.pdf"
    unconfirmed.write_bytes(b"a" * 5_000)
    time.sleep(0.2)
    unconfirmed.rename(named)
    with named.open("ab") as fh:
        fh.write(b"b" * 5_000)
    time.sleep(0.2)
    named.rename(final)
    assert wait_for(lambda: pipe.tracker.stats.completed == 1)
    time.sleep(0.6)
    assert paths(pipe) == ["invoice.pdf"]
    assert pipe.items()[0].kind is FileEventKind.CREATED


def test_cancelled_download(pipe: Pipe, downloads: Path) -> None:
    part = downloads / "big.iso.part"
    part.write_bytes(b"z" * 50_000)
    assert wait_for(lambda: pipe.tracker.is_pending(str(part)))
    part.unlink()
    assert wait_for(lambda: pipe.tracker.stats.cancelled == 1)
    time.sleep(0.6)
    assert pipe.items() == []
