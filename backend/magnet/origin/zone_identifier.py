"""Zone.Identifier reader (spec §5.5): where a downloaded file came from.

Windows browsers attach a small alternate data stream to downloads,
``file:Zone.Identifier``, in INI format::

    [ZoneTransfer]
    ZoneId=3
    ReferrerUrl=https://github.com/me/smart-task-manager
    HostUrl=https://codeload.github.com/…/main.zip

``ZoneId`` 3 = Internet. ``HostUrl`` (the download URL) and ``ReferrerUrl``
(the page it was started from) are the strongest download evidence Magnet has
without a browser extension — but they are **not guaranteed**: some browsers,
settings and private windows omit them.

Strictly read-only (spec §5.5 "read only, never strip"): the stream is opened
for reading with full sharing (read, write, delete) and closed at once, so a
browser finishing a download or the user deleting the file is never blocked.
At most 64 KB is read; real streams are a few hundred bytes.
"""

from __future__ import annotations

import configparser
import sys
from dataclasses import dataclass, field

from magnet.core.logging import get_logger

log = get_logger(__name__)

STREAM = "Zone.Identifier"
MAX_BYTES = 64 * 1024

ZONE_NAMES = {
    0: "local_machine",
    1: "local_intranet",
    2: "trusted",
    3: "internet",
    4: "restricted",
}


@dataclass(frozen=True, slots=True)
class ZoneInfo:
    zone_id: int | None
    host_url: str | None  # the download URL
    referrer_url: str | None  # the page the download started from
    fields: dict[str, str] = field(default_factory=dict)  # every key, lower-cased

    @property
    def zone_name(self) -> str | None:
        return ZONE_NAMES.get(self.zone_id) if self.zone_id is not None else None

    @property
    def has_url(self) -> bool:
        return bool(self.host_url or self.referrer_url)


def parse(text: str) -> ZoneInfo | None:
    """Parse the stream's text. None if it has no [ZoneTransfer] section."""
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    parser.optionxform = str.lower  # type: ignore[assignment, method-assign]
    try:
        parser.read_string(text)
    except configparser.Error:
        return None
    section = next((s for s in parser.sections() if s.lower() == "zonetransfer"), None)
    if section is None:
        return None
    values = {k: v.strip() for k, v in parser.items(section)}
    raw_zone = values.get("zoneid", "")
    zone_id = int(raw_zone) if raw_zone.lstrip("-").isdigit() else None
    return ZoneInfo(
        zone_id=zone_id,
        host_url=values.get("hosturl") or None,
        referrer_url=values.get("referrerurl") or None,
        fields=values,
    )


def decode(data: bytes) -> str:
    """Streams are usually ASCII/UTF-8; some tools write UTF-16 with a BOM."""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", errors="replace")
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _GENERIC_READ = 0x80000000
    _SHARE_ALL = 0x1 | 0x2 | 0x4
    _OPEN_EXISTING = 3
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

    def read_stream_bytes(path: str) -> bytes | None:
        """The raw stream, or None if the file has none (or can't be opened)."""
        handle = _k32.CreateFileW(
            f"{path}:{STREAM}", _GENERIC_READ, _SHARE_ALL, None, _OPEN_EXISTING, 0, None
        )
        if not handle or handle == _INVALID:
            return None
        try:
            buf = ctypes.create_string_buffer(MAX_BYTES)
            got = wintypes.DWORD(0)
            if not _k32.ReadFile(handle, buf, MAX_BYTES, ctypes.byref(got), None):
                return None
            return buf.raw[: got.value]
        finally:
            _k32.CloseHandle(handle)

else:  # pragma: no cover - alternate data streams exist only on Windows (NTFS)

    def read_stream_bytes(path: str) -> bytes | None:
        return None


def read_zone_identifier(path: str) -> ZoneInfo | None:
    """Zone information for ``path``; None if there is no (usable) stream. Never raises."""
    try:
        data = read_stream_bytes(path)
    except OSError:
        return None
    if not data:
        return None
    info = parse(decode(data))
    if info is None:
        log.info("zone identifier present but unreadable")
    return info
