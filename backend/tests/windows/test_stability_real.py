"""M1.11 on real Windows: the gate never interferes with a writer, and the full chain works."""

from __future__ import annotations

import ctypes
import sys
import threading
import time
from collections.abc import Callable, Iterator
from ctypes import wintypes
from pathlib import Path

import pytest

from magnet.collectors.downloads import DownloadTracker
from magnet.collectors.file_watcher import FileEventProcessor, FileWatcher
from magnet.collectors.periodic import PeriodicThread
from magnet.core.clock import SystemClock
from magnet.core.observations import FileEventKind, FileObservation
from magnet.files.stability import StabilityGate, os_stat

pytestmark = pytest.mark.windows

GENERIC_WRITE = 0x40000000
CREATE_ALWAYS = 2
FILE_ATTRIBUTE_NORMAL = 0x80
INVALID_HANDLE = ctypes.c_void_p(-1).value


def wait_for(cond: Callable[[], bool], timeout: float = 15.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.05)
    return cond()


class ExclusiveWriter:
    """Writes a file through a handle opened with share mode 0: nobody else may open it."""

    def __init__(self, path: Path) -> None:
        if sys.platform != "win32":  # pragma: no cover
            raise RuntimeError("Windows only")
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateFileW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.HANDLE,
        ]
        k32.CreateFileW.restype = wintypes.HANDLE
        k32.WriteFile.argtypes = [
            wintypes.HANDLE,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
            ctypes.c_void_p,
        ]
        k32.WriteFile.restype = wintypes.BOOL
        k32.FlushFileBuffers.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        self.k32 = k32
        self.handle = k32.CreateFileW(
            str(path), GENERIC_WRITE, 0, None, CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, None
        )
        assert self.handle and self.handle != INVALID_HANDLE, ctypes.get_last_error()
        self.errors: list[int] = []

    def write(self, data: bytes) -> None:
        written = wintypes.DWORD(0)
        buf = ctypes.create_string_buffer(data)
        if not self.k32.WriteFile(self.handle, buf, len(data), ctypes.byref(written), None):
            self.errors.append(ctypes.get_last_error())
        self.k32.FlushFileBuffers(self.handle)

    def close(self) -> None:
        self.k32.CloseHandle(self.handle)


def test_gate_never_blocks_an_exclusive_writer(tmp_path: Path) -> None:
    target = tmp_path / "recording.wav"
    writer = ExclusiveWriter(target)
    out: list[FileObservation] = []
    gate = StabilityGate(out.append, SystemClock(), interval_ms=200, checks=3)
    gate.submit(
        FileObservation(int(time.time() * 1000), FileEventKind.CREATED, str(target), str(tmp_path))
    )
    ticker = PeriodicThread(gate.tick, 0.05, name="tick").start()
    try:
        for _ in range(30):  # 3 s of writing while the gate keeps looking
            writer.write(b"\x00" * 4096)
            time.sleep(0.1)
        assert out == []  # still changing: not released
        assert writer.errors == []  # the writer was never disturbed
        assert gate.stats.stat_errors == 0  # and looking never failed, even share mode 0
    finally:
        writer.close()
    assert wait_for(lambda: len(out) == 1, timeout=5)
    assert os_stat(str(target)) == (30 * 4096, target.stat().st_mtime_ns)
    ticker.stop()


@pytest.fixture
def chain(tmp_path: Path) -> Iterator[tuple[Path, list[FileObservation], StabilityGate]]:
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    out: list[FileObservation] = []
    lock = threading.Lock()

    def emit(o: FileObservation) -> None:
        with lock:
            out.append(o)

    clock = SystemClock()
    tracker = DownloadTracker()
    gate = StabilityGate(emit, clock, is_pending=tracker.is_pending, interval_ms=200)

    def after_watcher(o: FileObservation) -> None:
        for x in tracker.process(o):
            gate.submit(x)

    proc = FileEventProcessor([downloads], after_watcher, clock, window_ms=300)
    watcher = FileWatcher(proc, [downloads], flush_interval_s=0.05).start()
    ticker = PeriodicThread(gate.tick, 0.05, name="tick").start()
    time.sleep(0.3)
    yield downloads, out, gate
    watcher.stop()
    ticker.stop()


def test_full_chain_firefox_download_recorded_once_complete(
    chain: tuple[Path, list[FileObservation], StabilityGate],
) -> None:
    downloads, out, _gate = chain
    final, part = downloads / "manual.pdf", downloads / "manual.pdf.part"
    final.write_bytes(b"")
    with part.open("wb") as fh:
        for _ in range(20):  # 2 s download
            fh.write(b"%" * 20_000)
            fh.flush()
            time.sleep(0.1)
    part.replace(final)
    assert wait_for(lambda: len(out) >= 1)
    time.sleep(1.5)  # give any stray duplicate time to show up
    assert [(o.kind, Path(o.path).name) for o in out] == [(FileEventKind.CREATED, "manual.pdf")]
    assert out[0].temp_path is not None
    assert final.stat().st_size == 400_000


def test_full_chain_replace_save(chain: tuple[Path, list[FileObservation], StabilityGate]) -> None:
    downloads, out, _gate = chain
    doc = downloads / "letter.docx"
    doc.write_bytes(b"v1")
    assert wait_for(lambda: len(out) == 1)
    # Word-style save: write temp, move original away, move temp in, delete old.
    tmp_new = downloads / "~WRL0001.tmp"
    tmp_old = downloads / "~WRL0002.tmp"
    tmp_new.write_bytes(b"v2-longer")
    doc.replace(tmp_old)
    tmp_new.replace(doc)
    tmp_old.unlink()
    assert wait_for(lambda: len(out) >= 2, timeout=15)
    time.sleep(1.5)
    assert [(o.kind, Path(o.path).name) for o in out] == [
        (FileEventKind.CREATED, "letter.docx"),
        (FileEventKind.MODIFIED, "letter.docx"),
    ]
    assert not any(Path(o.path).suffix == ".tmp" for o in out)
