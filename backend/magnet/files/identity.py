"""File identity (spec §5.4): volume serial number + file ID.

The identity is what lets Magnet follow a file through renames and moves on the
same volume, so it is captured the first time a file is seen (from M1 on): it
cannot be recovered later for files recorded without it.

Primary source: ``GetFileInformationByHandleEx(FileIdInfo)`` — 64-bit volume
serial and 128-bit file ID (also correct on ReFS). Fallback:
``GetFileInformationByHandle`` — 32-bit serial and 64-bit file index, widened to
16 bytes. A given volume always answers the same way, so identities stay
comparable.

The handle is opened for *attributes only*, with full sharing (read, write and
delete) and ``FILE_FLAG_BACKUP_SEMANTICS``, and closed immediately: Magnet can
never block a save, rename or delete (spec §2.4). Attribute-only access also does
not download OneDrive online-only files.

Storage: SQLite integers are signed 64-bit, so ``volume_serial_for_db`` maps the
unsigned serial into that range and ``volume_serial_from_db`` maps it back.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from magnet.core.logging import get_logger

log = get_logger(__name__)

_U64 = 1 << 64
_I64_MAX = (1 << 63) - 1


@dataclass(frozen=True, slots=True)
class FileIdentity:
    volume_serial: int  # unsigned
    file_id: bytes  # always 16 bytes
    method: Literal["file_id_info", "by_handle", "stat"]

    @property
    def volume_serial_for_db(self) -> int:
        return volume_serial_for_db(self.volume_serial)


def volume_serial_for_db(serial: int) -> int:
    """Unsigned 64-bit → signed 64-bit (SQLite INTEGER), reversibly."""
    if not 0 <= serial < _U64:
        raise ValueError("volume serial out of range")
    return serial - _U64 if serial > _I64_MAX else serial


def volume_serial_from_db(value: int) -> int:
    return value + _U64 if value < 0 else value


def _widen(index: int) -> bytes:
    return index.to_bytes(8, "little") + bytes(8)


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)

    FILE_READ_ATTRIBUTES = 0x0080
    FILE_SHARE_ALL = 0x1 | 0x2 | 0x4  # read | write | delete
    OPEN_EXISTING = 3
    FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
    FILE_ID_INFO_CLASS = 18
    INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value

    class _FILE_ID_INFO(ctypes.Structure):
        _fields_ = [("VolumeSerialNumber", ctypes.c_ulonglong), ("FileId", ctypes.c_ubyte * 16)]

    class _BY_HANDLE_FILE_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("dwFileAttributes", wintypes.DWORD),
            ("ftCreationTime", wintypes.FILETIME),
            ("ftLastAccessTime", wintypes.FILETIME),
            ("ftLastWriteTime", wintypes.FILETIME),
            ("dwVolumeSerialNumber", wintypes.DWORD),
            ("nFileSizeHigh", wintypes.DWORD),
            ("nFileSizeLow", wintypes.DWORD),
            ("nNumberOfLinks", wintypes.DWORD),
            ("nFileIndexHigh", wintypes.DWORD),
            ("nFileIndexLow", wintypes.DWORD),
        ]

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
    _k32.GetFileInformationByHandleEx.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    _k32.GetFileInformationByHandleEx.restype = wintypes.BOOL
    _k32.GetFileInformationByHandle.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_BY_HANDLE_FILE_INFORMATION),
    ]
    _k32.GetFileInformationByHandle.restype = wintypes.BOOL
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.CloseHandle.restype = wintypes.BOOL

    def open_for_identity(path: str) -> int | None:
        """Attribute-only handle with full sharing, or None. Caller must close it."""
        handle = _k32.CreateFileW(
            path,
            FILE_READ_ATTRIBUTES,
            FILE_SHARE_ALL,
            None,
            OPEN_EXISTING,
            FILE_FLAG_BACKUP_SEMANTICS,
            None,
        )
        if not handle or handle == INVALID_HANDLE_VALUE:
            return None
        return int(handle)

    def close_handle(handle: int) -> None:
        _k32.CloseHandle(handle)

    def _identity_from_handle(handle: int, prefer_file_id_info: bool) -> FileIdentity | None:
        if prefer_file_id_info:
            info = _FILE_ID_INFO()
            if _k32.GetFileInformationByHandleEx(
                handle, FILE_ID_INFO_CLASS, ctypes.byref(info), ctypes.sizeof(info)
            ):
                return FileIdentity(
                    int(info.VolumeSerialNumber), bytes(info.FileId), "file_id_info"
                )
        legacy = _BY_HANDLE_FILE_INFORMATION()
        if _k32.GetFileInformationByHandle(handle, ctypes.byref(legacy)):
            index = (int(legacy.nFileIndexHigh) << 32) | int(legacy.nFileIndexLow)
            return FileIdentity(int(legacy.dwVolumeSerialNumber), _widen(index), "by_handle")
        return None

    def get_identity(path: str, *, prefer_file_id_info: bool = True) -> FileIdentity | None:
        """Identity of ``path``, or None if it is gone or Windows refuses (never raises)."""
        handle = open_for_identity(path)
        if handle is None:
            return None
        try:
            return _identity_from_handle(handle, prefer_file_id_info)
        finally:
            close_handle(handle)  # immediately: never hold a file open

else:  # pragma: no cover - other OSes only matter for running tests

    def get_identity(path: str, *, prefer_file_id_info: bool = True) -> FileIdentity | None:
        try:
            st = Path(path).stat()
        except OSError:
            return None
        return FileIdentity(st.st_dev % _U64, _widen(st.st_ino % _U64), "stat")
