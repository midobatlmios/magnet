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

The way back, from an identity to where the file is now (``path_of``, M6.1), asks
Windows to open the file by its ID (``OpenFileById``): no folder is searched and no
administrator rights are needed. It works on NTFS and ReFS. USB sticks with FAT or exFAT
cannot open by ID, so nothing is found there. NTFS puts a use counter in the ID, so the
ID of a deleted file does not lead to the next file in its place.

Storage: SQLite integers are signed 64-bit, so ``volume_serial_for_db`` maps the
unsigned serial into that range and ``volume_serial_from_db`` maps it back.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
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

    class _FILE_ID_DESCRIPTOR(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("Type", ctypes.c_int),
            ("ExtendedFileId", ctypes.c_ubyte * 16),
        ]

    EXTENDED_FILE_ID_TYPE = 2
    MAX_LONG_PATH = 32_768

    _k32.OpenFileById.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_FILE_ID_DESCRIPTOR),
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    _k32.OpenFileById.restype = wintypes.HANDLE
    _k32.GetFinalPathNameByHandleW.argtypes = [
        wintypes.HANDLE,
        wintypes.LPWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
    ]
    _k32.GetFinalPathNameByHandleW.restype = wintypes.DWORD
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

    def _path_from_handle(handle: int) -> str | None:
        buffer = ctypes.create_unicode_buffer(MAX_LONG_PATH)
        length = _k32.GetFinalPathNameByHandleW(handle, buffer, MAX_LONG_PATH, 0)
        if not 0 < length < MAX_LONG_PATH:
            return None  # e.g. a volume without a drive letter
        path = buffer.value
        if path.startswith("\\\\?\\UNC\\"):
            return "\\\\" + path[8:]
        return path.removeprefix("\\\\?\\")

    def real_path(path: str) -> str | None:
        """``path`` as Windows itself writes it (junctions and short names resolved)."""
        handle = open_for_identity(path)
        if handle is None:
            return None
        try:
            return _path_from_handle(handle)
        finally:
            close_handle(handle)

    def path_of(volume_serial: int, file_id: bytes, near: str) -> str | None:
        """Where the file with this identity is now, or None (never raises).

        ``volume_serial`` is unsigned. ``near`` is a path on the same volume, for example
        where the file was: it does not have to exist any more.
        """
        hint = None
        for place in (PureWindowsPath(near), *PureWindowsPath(near).parents):
            hint = open_for_identity(str(place))
            if hint is not None:
                break
        if hint is None:
            return None
        try:
            wanted = _FILE_ID_DESCRIPTOR(
                ctypes.sizeof(_FILE_ID_DESCRIPTOR),
                EXTENDED_FILE_ID_TYPE,
                (ctypes.c_ubyte * 16)(*file_id),
            )
            handle = _k32.OpenFileById(
                hint,
                ctypes.byref(wanted),
                FILE_READ_ATTRIBUTES,
                FILE_SHARE_ALL,
                None,
                FILE_FLAG_BACKUP_SEMANTICS,
            )
        finally:
            close_handle(hint)
        if not handle or handle == INVALID_HANDLE_VALUE:
            return None
        try:
            # The same ID on another volume is another file.
            found = _identity_from_handle(handle, prefer_file_id_info=True)
            if found is None or (found.volume_serial, found.file_id) != (volume_serial, file_id):
                return None
            return _path_from_handle(handle)
        finally:
            close_handle(handle)

else:  # pragma: no cover - other OSes only matter for running tests

    def get_identity(path: str, *, prefer_file_id_info: bool = True) -> FileIdentity | None:
        try:
            st = Path(path).stat()
        except OSError:
            return None
        return FileIdentity(st.st_dev % _U64, _widen(st.st_ino % _U64), "stat")

    def real_path(path: str) -> str | None:
        return None

    def path_of(volume_serial: int, file_id: bytes, near: str) -> str | None:
        return None
