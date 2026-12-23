"""File metadata (spec §5.3 step 5): size, timestamps, type.

Reads attributes with ``stat`` and, to confirm the type, the **first 16 bytes**
only — never the rest of the file (spec §16: no reading file contents beyond
signatures). Those bytes are read through a handle opened with full sharing
(read, write *and delete*) and closed at once, so a save, rename or delete in
another app is never blocked (spec §2.4). Python's ``open()`` would not share
delete, so it is not used for this on Windows.

OneDrive online-only files (placeholders) are never read: touching their data
would make OneDrive download them (spec §21). Their type comes from the
extension alone and ``placeholder`` is set.
"""

from __future__ import annotations

import os
import stat as stat_mod
import sys
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import BinaryIO

from magnet.core.logging import get_logger
from magnet.files.filetypes import TypeVerdict, classify

log = get_logger(__name__)

HEAD_BYTES = 16

# Windows file attributes that mark cloud placeholders / offline data.
FILE_ATTRIBUTE_OFFLINE = 0x0000_1000
FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS = 0x0040_0000  # OneDrive "online-only" files
# Deliberately NOT used: 0x0004_0000. Windows defines it both as RECALL_ON_OPEN and
# as FILE_ATTRIBUTE_EA ("has extended attributes"). On this machine 26 ordinary
# downloaded files carry it (Smart App Control caches verdicts in extended
# attributes), so treating it as "placeholder" was a false positive (M1.13).
PLACEHOLDER_ATTRIBUTES = FILE_ATTRIBUTE_OFFLINE | FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS


@dataclass(frozen=True, slots=True)
class FileMetadata:
    size: int
    created_ms: int | None
    modified_ms: int
    type: TypeVerdict
    placeholder: bool  # OneDrive online-only: data not read
    attributes: int  # raw Windows file attributes (0 elsewhere)


if sys.platform == "win32":
    import ctypes
    import msvcrt
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _GENERIC_READ = 0x80000000
    _SHARE_ALL = 0x1 | 0x2 | 0x4
    _OPEN_EXISTING = 3
    _FLAG_SEQUENTIAL_SCAN = 0x08000000
    _INVALID = wintypes.HANDLE(-1).value

    _k32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    _k32.CreateFileW.restype = wintypes.HANDLE
    _k32.ReadFile.argtypes = [
        wintypes.HANDLE,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.c_void_p,
    ]
    _k32.ReadFile.restype = wintypes.BOOL
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.CloseHandle.restype = wintypes.BOOL

    def read_head(path: str, n: int = HEAD_BYTES) -> bytes | None:
        """First ``n`` bytes with full sharing; None if the file can't be opened."""
        handle = _k32.CreateFileW(
            path, _GENERIC_READ, _SHARE_ALL, None, _OPEN_EXISTING, _FLAG_SEQUENTIAL_SCAN, None
        )
        if not handle or handle == _INVALID:
            return None
        try:
            buf = ctypes.create_string_buffer(n)
            got = wintypes.DWORD(0)
            if not _k32.ReadFile(handle, buf, n, ctypes.byref(got), None):
                return None
            return buf.raw[: got.value]
        finally:
            _k32.CloseHandle(handle)

    def open_shared(path: str) -> BinaryIO | None:
        """The file for reading, with full sharing; None if it can't be opened. To be
        closed soon: its folder cannot be renamed while it is open."""
        handle = _k32.CreateFileW(
            path, _GENERIC_READ, _SHARE_ALL, None, _OPEN_EXISTING, _FLAG_SEQUENTIAL_SCAN, None
        )
        if not handle or handle == _INVALID:
            return None
        try:
            fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY | os.O_NOINHERIT)
        except OSError:
            _k32.CloseHandle(handle)
            return None
        return os.fdopen(fd, "rb")  # closes the handle too

    def read_whole(path: str, limit: int) -> bytes | None:
        """The whole file, to show it to the user (D55); full sharing, closed at once.
        None if it cannot be read or is larger than ``limit``."""
        handle = _k32.CreateFileW(
            path, _GENERIC_READ, _SHARE_ALL, None, _OPEN_EXISTING, _FLAG_SEQUENTIAL_SCAN, None
        )
        if not handle or handle == _INVALID:
            return None
        try:
            buf = ctypes.create_string_buffer(1 << 20)
            got = wintypes.DWORD(0)
            data = bytearray()
            while len(data) <= limit:
                if not _k32.ReadFile(handle, buf, len(buf), ctypes.byref(got), None):
                    return None
                if not got.value:
                    return bytes(data)
                data += memoryview(buf)[: got.value]
            return None
        finally:
            _k32.CloseHandle(handle)

else:  # pragma: no cover - other OSes only matter for running tests

    def read_head(path: str, n: int = HEAD_BYTES) -> bytes | None:
        try:
            with Path(path).open("rb") as fh:
                return fh.read(n)
        except OSError:
            return None

    def open_shared(path: str) -> BinaryIO | None:
        try:
            return Path(path).open("rb")
        except OSError:
            return None

    def read_whole(path: str, limit: int) -> bytes | None:
        try:
            data = Path(path).read_bytes()
        except OSError:
            return None
        return data if len(data) <= limit else None


def is_placeholder(attributes: int) -> bool:
    return bool(attributes & PLACEHOLDER_ATTRIBUTES)


def read_metadata(path: str) -> FileMetadata | None:
    """Metadata for a regular file; None if it is gone, not a file, or unreadable."""
    try:
        st = Path(path).stat()
    except OSError:
        return None
    if not stat_mod.S_ISREG(st.st_mode):
        return None
    attributes = int(getattr(st, "st_file_attributes", 0))
    placeholder = is_placeholder(attributes)
    head = None if placeholder or st.st_size == 0 else read_head(path)
    birth = getattr(st, "st_birthtime_ns", None)
    return FileMetadata(
        size=st.st_size,
        created_ms=birth // 1_000_000 if birth is not None else None,
        modified_ms=st.st_mtime_ns // 1_000_000,
        type=classify(PureWindowsPath(path).suffix, head),
        placeholder=placeholder,
        attributes=attributes,
    )
