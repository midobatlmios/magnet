"""Minimal parser for Windows shortcut (.lnk) files — [MS-SHLLINK].

Only what Magnet needs: the shortcut's target path. Pure Python, read-only, no
COM and no extra dependency (spec §12 allowed "a small .lnk parser"). Anything
malformed returns None; nothing here raises on bad input.

Where the target path lives, in order of preference:

1. LinkInfo → local base path (+ common path suffix), Unicode form if present.
2. LinkInfo → network share name + suffix (``\\\\server\\share\\…``).
3. StringData → working directory + relative path (shortcuts without LinkInfo).
4. Only an ItemIDList (common in the Recent folder for files opened through
   Explorer's virtual views): ``resolve_id_list`` asks Windows'
   ``SHGetPathFromIDListW``, which succeeds for real file-system items.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from pathlib import PureWindowsPath

HEADER_SIZE = 0x4C
LINK_CLSID = bytes.fromhex("0114020000000000c000000000000046")

HAS_ID_LIST = 0x01
HAS_LINK_INFO = 0x02
HAS_NAME = 0x04
HAS_RELATIVE_PATH = 0x08
HAS_WORKING_DIR = 0x10
HAS_ARGUMENTS = 0x20
HAS_ICON_LOCATION = 0x40
IS_UNICODE = 0x80

VOLUME_ID_AND_LOCAL_BASE_PATH = 0x1
COMMON_NETWORK_RELATIVE_LINK = 0x2

MAX_LNK_BYTES = 1 << 20  # real shortcuts are a few KB


@dataclass(frozen=True, slots=True)
class ShellLink:
    target: str | None
    working_dir: str | None
    relative_path: str | None
    is_network: bool
    id_list: bytes | None = None  # raw ItemIDList (incl. terminator) for shell resolution


def _u16(data: bytes, off: int) -> int:
    return int(struct.unpack_from("<H", data, off)[0])


def _u32(data: bytes, off: int) -> int:
    return int(struct.unpack_from("<I", data, off)[0])


def _ansi(data: bytes, off: int) -> str:
    end = data.index(b"\x00", off)
    raw = data[off:end]
    try:
        return raw.decode("mbcs")  # the system ANSI code page (Windows only)
    except LookupError:  # pragma: no cover - non-Windows
        return raw.decode("cp1252", errors="replace")


def _unicode(data: bytes, off: int) -> str:
    end = off
    while end + 1 < len(data) and data[end : end + 2] != b"\x00\x00":
        end += 2
    return data[off:end].decode("utf-16-le", errors="replace")


def _join(base: str, suffix: str) -> str:
    if not suffix:
        return base
    if base.endswith("\\"):
        return base + suffix
    return f"{base}\\{suffix}"


def _link_info_target(data: bytes, start: int) -> tuple[str | None, bool]:
    header_size = _u32(data, start + 4)
    flags = _u32(data, start + 8)
    local_off = _u32(data, start + 16)
    net_off = _u32(data, start + 20)
    suffix_off = _u32(data, start + 24)
    local_off_u = suffix_off_u = 0
    if header_size >= 0x24:
        local_off_u = _u32(data, start + 28)
        suffix_off_u = _u32(data, start + 32)

    if suffix_off_u:
        suffix = _unicode(data, start + suffix_off_u)
    elif suffix_off:
        suffix = _ansi(data, start + suffix_off)
    else:
        suffix = ""

    if flags & VOLUME_ID_AND_LOCAL_BASE_PATH:
        if local_off_u:
            base = _unicode(data, start + local_off_u)
        else:
            base = _ansi(data, start + local_off)
        return _join(base, suffix), False

    if flags & COMMON_NETWORK_RELATIVE_LINK and net_off:
        cnr = start + net_off
        net_name_off = _u32(data, cnr + 8)
        if net_name_off > 0x14:
            name = _unicode(data, cnr + _u32(data, cnr + 20))
        else:
            name = _ansi(data, cnr + net_name_off)
        return _join(name, suffix), True
    return None, False


def _read_strings(data: bytes, off: int, flags: int) -> dict[int, str]:
    """StringData section: present strings in a fixed order, each length-prefixed."""
    out: dict[int, str] = {}
    unicode = bool(flags & IS_UNICODE)
    for flag in (HAS_NAME, HAS_RELATIVE_PATH, HAS_WORKING_DIR, HAS_ARGUMENTS, HAS_ICON_LOCATION):
        if not flags & flag:
            continue
        count = _u16(data, off)
        off += 2
        size = count * 2 if unicode else count
        raw = data[off : off + size]
        if len(raw) < size:
            break
        out[flag] = raw.decode("utf-16-le" if unicode else "cp1252", errors="replace")
        off += size
    return out


def parse_lnk(data: bytes) -> ShellLink | None:
    """Parse shortcut bytes. None if they are not a valid shell link."""
    try:
        if len(data) < HEADER_SIZE or _u32(data, 0) != HEADER_SIZE:
            return None
        if data[4:20] != LINK_CLSID:
            return None
        flags = _u32(data, 0x14)
        off = HEADER_SIZE
        id_list: bytes | None = None
        if flags & HAS_ID_LIST:
            size = _u16(data, off)
            id_list = data[off + 2 : off + 2 + size]
            if len(id_list) < size:
                return None
            off += 2 + size
        target: str | None = None
        is_network = False
        if flags & HAS_LINK_INFO:
            link_info_size = _u32(data, off)
            target, is_network = _link_info_target(data, off)
            off += link_info_size
        strings = _read_strings(data, off, flags)
        working_dir = strings.get(HAS_WORKING_DIR)
        relative = strings.get(HAS_RELATIVE_PATH)
        if target is None and working_dir and relative:
            target = str(PureWindowsPath(working_dir, relative))
        return ShellLink(target or None, working_dir, relative, is_network, id_list)
    except (struct.error, ValueError, IndexError):
        return None


def resolve_id_list(id_list: bytes) -> str | None:
    """File-system path for a raw ItemIDList via the Windows shell; None if virtual."""
    import sys

    if sys.platform != "win32" or not id_list:  # pragma: no cover - other OSes
        return None
    import ctypes
    from ctypes import wintypes

    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    shell32.SHGetPathFromIDListW.argtypes = [ctypes.c_void_p, wintypes.LPWSTR]
    shell32.SHGetPathFromIDListW.restype = wintypes.BOOL
    # The list must end with a 2-byte zero terminator; make sure it does.
    raw = id_list if id_list.endswith(b"\x00\x00") else id_list + b"\x00\x00"
    pidl = ctypes.create_string_buffer(raw, len(raw))
    out = ctypes.create_unicode_buffer(32_768)
    try:
        ok = shell32.SHGetPathFromIDListW(pidl, out)
    except OSError:
        return None
    return out.value if ok and out.value else None
