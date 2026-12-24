"""M1.17: .lnk parsing (synthetic, any OS) and real shortcuts / Recent folder (Windows)."""

from __future__ import annotations

import os
import struct
import subprocess
import sys
from pathlib import Path

import pytest

from magnet.origin.recent_items import (
    RecentItem,
    find_by_name,
    read_recent,
    recent_folder,
)
from magnet.origin.shell_link import (
    HAS_ID_LIST,
    HAS_LINK_INFO,
    HAS_RELATIVE_PATH,
    HAS_WORKING_DIR,
    IS_UNICODE,
    LINK_CLSID,
    parse_lnk,
)

# ------------------------------------------------------------------ synthetic builder


def _z_ansi(s: str) -> bytes:
    return s.encode("cp1252") + b"\x00"


def _z_utf16(s: str) -> bytes:
    return s.encode("utf-16-le") + b"\x00\x00"


def _string(s: str) -> bytes:
    return struct.pack("<H", len(s)) + s.encode("utf-16-le")


def build_lnk(
    *,
    local: str | None = None,
    suffix: str = "",
    unicode_paths: bool = False,
    network: str | None = None,
    working_dir: str | None = None,
    relative: str | None = None,
    id_list: bool = True,
) -> bytes:
    flags = IS_UNICODE
    body = b""
    if id_list:
        flags |= HAS_ID_LIST
        body += struct.pack("<H", 6) + b"\x04\x00\xaa\xbb\x00\x00"  # skipped by the parser
    if local is not None or network is not None:
        flags |= HAS_LINK_INFO
        header_size = 0x24 if unicode_paths else 0x1C
        volume_id = struct.pack("<IIII", 0x10, 3, 0x12345678, 0x10)
        blobs = b""
        offs: dict[str, int] = {}

        def add(name: str, blob: bytes) -> None:
            nonlocal blobs
            offs[name] = header_size + len(blobs)
            blobs += blob

        li_flags = 0
        if local is not None:
            li_flags |= 0x1
            add("volume", volume_id)
            add("local", _z_ansi(local) if not unicode_paths else _z_ansi("IGNORED"))
        if network is not None:
            li_flags |= 0x2
            cnr = struct.pack("<IIIII", 0x14 + len(_z_ansi(network)), 0, 0x14, 0, 0)
            add("network", cnr + _z_ansi(network))
        add("suffix", _z_ansi(suffix))
        if unicode_paths and local is not None:
            add("local_u", _z_utf16(local))
            add("suffix_u", _z_utf16(suffix))
        head = struct.pack(
            "<IIIIIII",
            0,  # size, patched below
            header_size,
            li_flags,
            offs.get("volume", 0),
            offs.get("local", 0),
            offs.get("network", 0),
            offs["suffix"],
        )
        if unicode_paths:
            head += struct.pack("<II", offs.get("local_u", 0), offs.get("suffix_u", 0))
        link_info = head + blobs
        link_info = struct.pack("<I", len(link_info)) + link_info[4:]
        body += link_info
    strings = b""
    if relative is not None:
        flags |= HAS_RELATIVE_PATH
        strings += _string(relative)
    if working_dir is not None:
        flags |= HAS_WORKING_DIR
        strings += _string(working_dir)
    header = struct.pack("<I", 0x4C) + LINK_CLSID + struct.pack("<I", flags) + bytes(0x4C - 24)
    return header + body + strings + b"\x00\x00\x00\x00"


# ------------------------------------------------------------------ parsing


def test_local_ansi_path() -> None:
    link = parse_lnk(build_lnk(local=r"C:\Users\PC\Desktop\banner.psd"))
    assert link is not None and link.target == r"C:\Users\PC\Desktop\banner.psd"
    assert not link.is_network


def test_unicode_path_preferred() -> None:
    target = r"C:\Users\PC\Desktop\Technique Résistances Maroc\schéma.pdf"
    link = parse_lnk(build_lnk(local=target, unicode_paths=True))
    assert link is not None and link.target == target


def test_base_plus_suffix() -> None:
    link = parse_lnk(build_lnk(local="C:\\", suffix=r"Users\PC\a.txt"))
    assert link is not None and link.target == r"C:\Users\PC\a.txt"


def test_network_share() -> None:
    link = parse_lnk(build_lnk(network=r"\\nas\clients", suffix=r"acme\brief.docx"))
    assert link is not None and link.is_network
    assert link.target == r"\\nas\clients\acme\brief.docx"


def test_no_link_info_uses_working_dir_and_relative_path() -> None:
    link = parse_lnk(
        build_lnk(working_dir=r"C:\Users\PC\Documents", relative=r"notes.txt", id_list=False)
    )
    assert link is not None and link.target == r"C:\Users\PC\Documents\notes.txt"


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"not a shortcut at all" * 10,
        build_lnk(local=r"C:\a.txt")[:60],  # truncated header
        build_lnk(local=r"C:\a.txt")[:110],  # truncated inside LinkInfo
        b"\x4c\x00\x00\x00" + bytes(16) + bytes(60),  # wrong CLSID
    ],
)
def test_malformed_is_none(data: bytes) -> None:
    assert parse_lnk(data) is None


def test_link_without_any_target_has_none() -> None:
    link = parse_lnk(build_lnk(id_list=True))
    assert link is not None and link.target is None


# ------------------------------------------------------------------ Recent folder reading


def make_recent(folder: Path, name: str, target: str, mtime_s: float) -> Path:
    p = folder / f"{name}.lnk"
    p.write_bytes(build_lnk(local=target, unicode_paths=True))
    os.utime(p, (mtime_s, mtime_s))
    return p


def test_read_recent_newest_first_and_filters(tmp_path: Path) -> None:
    make_recent(tmp_path, "old", r"C:\a\old.docx", 1_700_000_000)
    make_recent(tmp_path, "new", r"C:\a\new.psd", 1_800_000_000)
    make_recent(tmp_path, "mid", r"C:\a\mid.pdf", 1_750_000_000)
    (tmp_path / "broken.lnk").write_bytes(b"garbage")
    (tmp_path / "notes.txt").write_text("not a shortcut", encoding="utf-8")
    (tmp_path / "AutomaticDestinations").mkdir()
    items = read_recent(tmp_path)
    assert [i.target for i in items] == [r"C:\a\new.psd", r"C:\a\mid.pdf", r"C:\a\old.docx"]
    assert items[0].opened_ms == 1_800_000_000_000
    recent_only = read_recent(tmp_path, since_ms=1_740_000_000_000)
    assert [i.target for i in recent_only] == [r"C:\a\new.psd", r"C:\a\mid.pdf"]


def test_read_recent_missing_folder(tmp_path: Path) -> None:
    assert read_recent(tmp_path / "nope") == []


def test_find_by_name_resolves_title_names_and_flags_ambiguity() -> None:
    items = [
        RecentItem(r"C:\P\stm\logo.png", 3, "a.lnk", False),
        RecentItem(r"C:\P\portfolio\logo.png", 2, "b.lnk", False),
        RecentItem(r"C:\P\stm\Brief.DOCX", 1, "c.lnk", False),
    ]
    assert [i.target for i in find_by_name("brief.docx", items)] == [r"C:\P\stm\Brief.DOCX"]
    assert len(find_by_name("logo.png", items)) == 2  # ambiguous: caller must not guess
    assert find_by_name("missing.txt", items) == []


def test_recent_folder_fallback_uses_appdata(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("APPDATA", str(tmp_path))
    assert recent_folder() == tmp_path / "Microsoft" / "Windows" / "Recent"
    monkeypatch.delenv("APPDATA")
    assert recent_folder() is None


# ------------------------------------------------------------------ real Windows shortcuts

windows_only = pytest.mark.windows


def make_real_shortcut(lnk: Path, target: Path) -> None:
    """Create a shortcut with Windows' own API (WScript.Shell), like Explorer does."""
    powershell = Path(
        os.environ["SYSTEMROOT"], "System32", "WindowsPowerShell", "v1.0", "powershell.exe"
    )
    # Paths travel in environment variables: with -Command, PowerShell 5.1 does not
    # put extra arguments in $args, and env vars need no quoting for spaces/accents.
    script = (
        "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:MAGNET_LNK); "
        "$s.TargetPath = $env:MAGNET_TARGET; $s.Save()"
    )
    env = {**os.environ, "MAGNET_LNK": str(lnk), "MAGNET_TARGET": str(target)}
    result = subprocess.run(
        [str(powershell), "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
        check=False,
    )
    assert result.returncode == 0, result.stderr


@windows_only
@pytest.mark.parametrize(
    "name",
    ["report.docx", "Technique Résistances Maroc – plan.pdf", "logo final (2).png"],  # noqa: RUF001
)
def test_real_shortcut_resolves(tmp_path: Path, name: str) -> None:
    target = tmp_path / "Client Files" / name
    target.parent.mkdir()
    target.write_bytes(b"x")
    lnk = tmp_path / f"{name}.lnk"
    make_real_shortcut(lnk, target)
    link = parse_lnk(lnk.read_bytes())
    assert link is not None
    assert link.target is not None and link.target.casefold() == str(target).casefold()


@windows_only
def test_id_list_resolution_through_the_shell(tmp_path: Path) -> None:
    """Shortcuts that hold only an ItemIDList are resolved by SHGetPathFromIDListW."""
    import ctypes
    from ctypes import wintypes

    from magnet.origin.shell_link import resolve_id_list

    target = tmp_path / "Résistances" / "plan.pdf"
    target.parent.mkdir()
    target.write_bytes(b"%PDF")
    shell32 = ctypes.WinDLL("shell32")
    shell32.ILCreateFromPathW.argtypes = [wintypes.LPCWSTR]
    shell32.ILCreateFromPathW.restype = ctypes.c_void_p
    shell32.ILGetSize.argtypes = [ctypes.c_void_p]
    shell32.ILGetSize.restype = wintypes.UINT
    shell32.ILFree.argtypes = [ctypes.c_void_p]
    pidl = shell32.ILCreateFromPathW(str(target))
    assert pidl
    try:
        raw = ctypes.string_at(pidl, shell32.ILGetSize(pidl))
    finally:
        shell32.ILFree(pidl)
    assert resolve_id_list(raw) == str(target)
    assert resolve_id_list(b"") is None


@windows_only
def test_internet_shell_items_do_not_resolve() -> None:
    """Found in the user's Recent folder: 50 shortcuts to web pages (Internet namespace)."""
    from magnet.origin.shell_link import resolve_id_list

    internet = bytes.fromhex("8053 1C87 A042 6910 A2EA 0800 2B30 309D".replace(" ", ""))
    id_list = (2 + 2 + 16).to_bytes(2, "little") + b"\x1f\x00" + internet + b"\x00\x00"
    assert resolve_id_list(id_list) is None


@windows_only
def test_real_recent_folder_resolves() -> None:
    from magnet.collectors.win32 import Win32FolderApi

    folder = recent_folder(Win32FolderApi())
    assert folder is not None and folder.is_dir()
    assert folder == Path(
        os.environ["USERPROFILE"], "AppData", "Roaming", "Microsoft", "Windows", "Recent"
    )
    _ = sys  # keep import used on non-Windows collection
