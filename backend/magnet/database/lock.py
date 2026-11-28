"""``magnet.lock``: only one process writes the database (architecture D6).

The engine holds the lock for its whole life. CLI commands that write take it
only while they run; if the engine holds it they refuse with a clear message.

The lock is an OS byte-range lock on ``<data_dir>/magnet.lock``, not a PID file:
the operating system releases it when the holding process exits or crashes, so
a stale lock can never block a restart. The holder's PID is written to the file
for diagnostics only.
"""

from __future__ import annotations

import contextlib
import os
import sys
from pathlib import Path
from types import TracebackType
from typing import IO

from magnet.core.errors import DatabaseError

LOCK_FILE_NAME = "magnet.lock"
# Lock one byte past the PID text so other processes can still read the PID.
_LOCK_OFFSET = 4096


class LockHeldError(DatabaseError):
    """Another process (usually the running engine) holds the write lock."""

    def __init__(self, path: Path, holder_pid: int | None) -> None:
        self.path = path
        self.holder_pid = holder_pid
        who = f"process {holder_pid}" if holder_pid else "another process"
        super().__init__(
            f"the Magnet database is in use by {who} (lock: {path}). "
            "Stop the Magnet engine and try again."
        )


def _try_lock(fh: IO[bytes]) -> bool:
    fh.seek(_LOCK_OFFSET)
    if sys.platform == "win32":
        import msvcrt

        try:
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True
    import fcntl  # pragma: no cover - non-Windows

    try:  # pragma: no cover
        fcntl.lockf(fh, fcntl.LOCK_EX | fcntl.LOCK_NB, 1, _LOCK_OFFSET)
    except OSError:  # pragma: no cover
        return False
    return True  # pragma: no cover


def _unlock(fh: IO[bytes]) -> None:
    fh.seek(_LOCK_OFFSET)
    if sys.platform == "win32":
        import msvcrt

        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
    else:  # pragma: no cover
        import fcntl

        fcntl.lockf(fh, fcntl.LOCK_UN, 1, _LOCK_OFFSET)


def read_holder_pid(path: Path) -> int | None:
    try:
        text = path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):
        return None
    return int(text) if text.isdigit() else None


class WriteLock:
    """Exclusive, non-blocking, process-wide write lock. Use as a context manager."""

    def __init__(self, data_dir: Path) -> None:
        self.path = data_dir / LOCK_FILE_NAME
        self._fh: IO[bytes] | None = None

    @property
    def held(self) -> bool:
        return self._fh is not None

    def acquire(self) -> WriteLock:
        if self._fh is not None:
            raise RuntimeError("lock already held by this object")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            # "a+b" creates the file without truncating the current holder's PID.
            fh = self.path.open("a+b")
        except OSError as exc:
            raise DatabaseError(f"cannot open lock file {self.path}: {exc}") from exc
        if not _try_lock(fh):
            fh.close()
            raise LockHeldError(self.path, read_holder_pid(self.path))
        fh.seek(0)
        fh.truncate()
        fh.write(str(os.getpid()).encode("ascii"))
        fh.flush()
        self._fh = fh
        return self

    def release(self) -> None:
        if self._fh is None:
            return
        fh, self._fh = self._fh, None
        with contextlib.suppress(OSError):
            fh.seek(0)
            fh.truncate()
            fh.flush()
        try:
            _unlock(fh)
        finally:
            fh.close()

    def __enter__(self) -> WriteLock:
        return self.acquire()

    def __exit__(
        self,
        _type: type[BaseException] | None,
        _value: BaseException | None,
        _tb: TracebackType | None,
    ) -> None:
        self.release()
