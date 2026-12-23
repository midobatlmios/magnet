"""Fingerprints of file contents: SHA-256, the fallback identity (spec §5.4, M6.2).

A file's ID is lost when it moves to another drive. Its content stays the same, so its
hash can still tell that a file there is probably the missing one (M6.3). Only the hash
is kept, never the content.

- Up to ``AT_ONCE`` (16 MB) the file is read into memory and closed before it is hashed.
  Windows refuses to rename a folder while a file in it is open, even with full sharing,
  so a file must not stay open for long (measured in M6.2).
- Larger files are read piece by piece and stay open for longer: ``stays_open`` says so,
  and the caller waits until nobody is at the PC.
- Above ``partial_over`` (512 MB) only the first, middle and last 4 MB and the size count.
  Such a hash is marked as partial. It is never equal to a full one.

A file that is not as it was recorded (size, modified time) gets no hash, and neither does
one that changes while it is read. Files that are only in OneDrive's cloud are not read,
because that would download them.
"""

from __future__ import annotations

import hashlib
import os
import stat as stat_mod
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from magnet.files.metadata import is_placeholder, open_shared

MB = 1024 * 1024
AT_ONCE = 16 * MB
PART = 4 * MB
_CHUNK = MB


class Interrupted(Exception):
    """The caller asked to stop. The file itself is fine: try it again soon."""


@dataclass(frozen=True, slots=True)
class Fingerprint:
    sha256: str
    partial: bool


def stays_open(size: int, partial_over: int) -> bool:
    """True if hashing keeps the file open for longer than a moment."""
    return AT_ONCE < size <= partial_over


def _as_recorded(st: os.stat_result, size: int, modified_ms: int) -> bool:
    return (
        stat_mod.S_ISREG(st.st_mode)
        and not is_placeholder(int(getattr(st, "st_file_attributes", 0)))
        and st.st_size == size
        and st.st_mtime_ns // 1_000_000 == modified_ms
    )


def _pieces(file: BinaryIO, size: int) -> list[bytes]:
    pieces = []
    for start in (0, (size - PART) // 2, size - PART):
        file.seek(start)
        pieces.append(file.read(PART))
    return pieces


def fingerprint(
    path: str,
    size: int,
    modified_ms: int,
    *,
    partial_over: int,
    cancelled: Callable[[], bool] = lambda: False,
) -> Fingerprint | None:
    """The hash of the file as it was recorded, or None if there is none to give.
    Raises ``Interrupted`` when ``cancelled`` says so in the middle of a large file."""
    digest = hashlib.sha256()
    partial = size > partial_over
    data: list[bytes] = []
    try:
        if not _as_recorded(Path(path).stat(), size, modified_ms):
            return None  # asked before opening: opening is what could start a download
        file = open_shared(path)
        if file is None:
            return None
        with file:
            if partial:
                data = _pieces(file, size)
            elif not stays_open(size, partial_over):
                data = [file.read(size)]
            else:
                # Up to the recorded size: a file that keeps growing has no end.
                for start in range(0, size, _CHUNK):
                    if cancelled():
                        raise Interrupted
                    digest.update(file.read(min(_CHUNK, size - start)))
            if not _as_recorded(os.fstat(file.fileno()), size, modified_ms):
                return None
    except OSError:
        return None  # gone, locked by its program, or the disk failed
    for piece in data:
        digest.update(piece)
    if partial:
        digest.update(size.to_bytes(8, "little"))
    return Fingerprint(digest.hexdigest(), partial)
