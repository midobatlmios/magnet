"""M1.2: magnet.lock — one writing process at a time (architecture D6)."""

from __future__ import annotations

import contextlib
import io
import os
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from magnet.cli import main
from magnet.database.lock import LockHeldError, WriteLock, read_holder_pid

HOLDER_SCRIPT = textwrap.dedent(
    """
    import os, sys, time
    from pathlib import Path
    from magnet.database.lock import WriteLock
    lock = WriteLock(Path(sys.argv[1])).acquire()
    print("locked", os.getpid(), flush=True)
    time.sleep(120)
    """
)


def _wait_for_exit(pid: int, timeout_s: float) -> None:
    if sys.platform != "win32":
        return
    import ctypes

    synchronize = 0x00100000
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(synchronize, False, pid)
    if not handle:
        return  # already gone
    try:
        kernel32.WaitForSingleObject(handle, int(timeout_s * 1000))
    finally:
        kernel32.CloseHandle(handle)


def acquire_soon(data_dir: Path, timeout_s: float = 5.0) -> WriteLock:
    """Windows frees a dead process's file locks "depending on available system
    resources" (LockFileEx docs), so not always at the instant it ends."""
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            return WriteLock(data_dir).acquire()
        except LockHeldError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.05)


class Holder:
    """A separate process holding the lock, like a running engine.

    On Windows the venv ``python.exe`` is a launcher that starts the real
    interpreter as a child, so ``Popen.pid`` is not the lock holder; the
    holder reports its own PID instead.
    """

    def __init__(self, data_dir: Path) -> None:
        self.proc = subprocess.Popen(
            [sys.executable, "-c", HOLDER_SCRIPT, str(data_dir)],
            stdout=subprocess.PIPE,
            text=True,
        )
        assert self.proc.stdout is not None
        word, pid = self.proc.stdout.readline().split()
        assert word == "locked"
        self.pid = int(pid)

    def kill(self) -> None:
        """Hard-kill the real holder (simulates a crash), wait until it has really
        ended, then reap the launcher. TerminateProcess only starts the ending."""
        with contextlib.suppress(OSError):
            os.kill(self.pid, signal.SIGTERM)  # TerminateProcess on Windows
        _wait_for_exit(self.pid, 10.0)
        self.proc.kill()
        self.proc.wait(10)
        if self.proc.stdout is not None:
            self.proc.stdout.close()


def test_acquire_and_release(tmp_path: Path) -> None:
    lock = WriteLock(tmp_path)
    with lock:
        assert lock.held
        assert read_holder_pid(lock.path) == os.getpid()
    assert not lock.held
    assert read_holder_pid(lock.path) is None
    with WriteLock(tmp_path):  # reusable after release
        pass


def test_second_holder_in_same_process_refused(tmp_path: Path) -> None:
    with WriteLock(tmp_path), pytest.raises(LockHeldError) as exc:
        WriteLock(tmp_path).acquire()
    assert exc.value.holder_pid == os.getpid()
    assert "Stop the Magnet engine" in str(exc.value)


def test_other_process_holding_lock_blocks_us(tmp_path: Path) -> None:
    holder = Holder(tmp_path)
    try:
        with pytest.raises(LockHeldError) as exc:
            WriteLock(tmp_path).acquire()
        assert exc.value.holder_pid == holder.pid
    finally:
        holder.kill()


def test_lock_freed_when_holder_crashes(tmp_path: Path) -> None:
    """A killed engine must never leave a stale lock behind."""
    holder = Holder(tmp_path)
    holder.kill()
    lock = acquire_soon(tmp_path)
    try:
        assert read_holder_pid(lock.path) == os.getpid()
    finally:
        lock.release()


def test_cli_upgrade_refused_while_engine_holds_lock(isolated_env: Path) -> None:
    data_dir = isolated_env / "Magnet"
    holder = Holder(data_dir)
    try:
        out, err = io.StringIO(), io.StringIO()
        code = main(["db", "upgrade"], out=out, err=err)
    finally:
        holder.kill()
    assert code == 1
    assert f"in use by process {holder.pid}" in err.getvalue()
    assert not (data_dir / "magnet.db").exists()  # nothing was written


def test_double_acquire_on_same_object_is_a_bug(tmp_path: Path) -> None:
    with WriteLock(tmp_path) as lock, pytest.raises(RuntimeError):
        lock.acquire()


def test_unreadable_pid_is_none(tmp_path: Path) -> None:
    p = tmp_path / "magnet.lock"
    p.write_text("not-a-pid", encoding="ascii")
    assert read_holder_pid(p) is None
    assert read_holder_pid(tmp_path / "missing.lock") is None
