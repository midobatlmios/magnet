"""Files as a user has them, and a record that shows any change to them (M6.9).

Windows keeps a "change time" for each file and folder that moves with every change:
contents, name, attributes, permissions, a stream added or removed. No program sets it by
accident. A folder's own times move when anything in it is created or deleted, so a file
that existed only for a moment shows too. When a file was last *read* is left out: Windows
notes that by itself.
"""

from __future__ import annotations

import ctypes
import hashlib
import io
import os
import sys
import zipfile
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path

from tests.unit.test_exif import build_tiff, jpeg, png

ZONE = (
    "[ZoneTransfer]\r\nZoneId=3\r\nReferrerUrl=https://github.com/me/atlas\r\n"
    "HostUrl=https://codeload.github.com/me/atlas/zip/main\r\n"
)
HIDDEN, SYSTEM = 0x2, 0x4


@dataclass(frozen=True)
class Seen:
    file_id: int
    names: int  # hard links
    attributes: int
    size: int
    created: int
    written: int
    changed: int
    streams: tuple[tuple[str, str], ...]  # name and hash, the contents first


def record(folder: Path) -> dict[str, Seen]:
    """Everything in ``folder``, and the folder itself."""
    found = {".": _seen(folder)}
    for path in folder.rglob("*"):
        found[str(path.relative_to(folder))] = _seen(path)
    return found


def differences(before: dict[str, Seen], after: dict[str, Seen]) -> list[str]:
    out = [f"gone: {name}" for name in before.keys() - after.keys()]
    out += [f"new: {name}" for name in after.keys() - before.keys()]
    for name in before.keys() & after.keys():
        old, new = vars(before[name]), vars(after[name])
        out += [f"{name}: {k} was {old[k]}, is {new[k]}" for k in old if old[k] != new[k]]
    return sorted(out)


def make(home: dict[str, Path], work: Path) -> None:
    """Downloads, documents, pictures and projects from before Magnet was there."""
    down, desk = home["downloads"], home["desktop"]
    (down / "invoice.pdf").write_bytes(b"%PDF-1.7\n" + b"invoice " * 400)
    _stream(down / "invoice.pdf", "Zone.Identifier", ZONE)
    _stream(down / "invoice.pdf", "note", "a stream of another program")
    (down / "photo.jpg").write_bytes(
        jpeg(build_tiff({271: "Canon", 272: "EOS 80D"}, {36867: "2026:12:20 10:11:12"}))
    )
    (down / "Études, été 夏.docx").write_bytes(document())
    (down / "~$notes.docx").write_bytes(b"\x05Owner")
    (down / "empty.txt").touch()
    (down / "no extension").write_text("no extension", encoding="utf-8")
    (down / "setup.exe").write_bytes(b"MZ" + bytes(500))
    (down / "film.mp4").write_bytes(bytes(4) + b"ftypisom" + os.urandom(3_000_000))
    old = down / "old.txt"
    old.write_text("from 2019", encoding="utf-8")
    os.utime(old, (1_550_000_000, 1_560_000_000))
    (down / "folder" / "deep").mkdir(parents=True)
    (down / "folder" / "deep" / "inside.csv").write_text("a;b\n1;2\n", encoding="utf-8")

    (desk / "read only.md").write_text("# notes\n", encoding="utf-8")
    (desk / "read only.md").chmod(0o444)
    (desk / "desktop.ini").write_text("[.ShellClassInfo]\n", encoding="utf-8")
    _attributes(desk / "desktop.ini", HIDDEN | SYSTEM)
    (desk / "one name.txt").write_text("one file, two names", encoding="utf-8")
    (desk / "other name.txt").hardlink_to(desk / "one name.txt")
    (home["screenshots"] / "Screenshot 2026-12-20 101112.png").write_bytes(png(build_tiff({})))

    atlas = work / "atlas"  # with a submodule, whose ".git" is a file
    for git, url in (
        (atlas / ".git", "https://github.com/me/atlas"),
        (atlas / ".git" / "modules" / "lib", "https://github.com/me/lib"),
    ):
        git.mkdir(parents=True)
        (git / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        (git / "config").write_text(f'[remote "origin"]\n\turl = {url}\n', encoding="utf-8")
    (atlas / "lib").mkdir()
    (atlas / "lib" / ".git").write_text("gitdir: ../.git/modules/lib\n", encoding="utf-8")
    (atlas / "package.json").write_text('{"name": "atlas"}', encoding="utf-8")
    (atlas / "readme.md").write_text("# Atlas\n", encoding="utf-8")
    harbor = work / "harbor"
    harbor.mkdir()
    (harbor / "pyproject.toml").write_text('[project]\nname = "harbor"\n', encoding="utf-8")


def document() -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as z:
        z.writestr("word/document.xml", "<w:document/>")
    return data.getvalue()


def download(path: Path) -> None:
    """As a browser does it: under another name first, marked when it is complete."""
    part = path.with_name(path.name + ".crdownload")
    part.write_bytes(b"PK\x03\x04" + os.urandom(20_000))
    _stream(part, "Zone.Identifier", ZONE)
    part.rename(path)


def _stream(path: Path, name: str, text: str) -> None:
    with open(f"{path}:{name}", "w", encoding="utf-8", newline="") as fh:  # noqa: PTH123
        fh.write(text)


if sys.platform == "win32":
    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _INVALID = wintypes.HANDLE(-1).value
    _NO_MORE = 38  # ERROR_HANDLE_EOF: no stream, or no further one

    class _BASIC_INFO(ctypes.Structure):
        _fields_ = [
            ("created", ctypes.c_longlong),
            ("read", ctypes.c_longlong),
            ("written", ctypes.c_longlong),
            ("changed", ctypes.c_longlong),
            ("attributes", wintypes.DWORD),
        ]

    class _STREAM(ctypes.Structure):
        _fields_ = [("size", ctypes.c_longlong), ("name", ctypes.c_wchar * 296)]

    _k32.CreateFileW.restype = wintypes.HANDLE
    _k32.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]  # fmt: skip
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.GetFileInformationByHandleEx.argtypes = [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
    ]  # fmt: skip
    _k32.FindFirstStreamW.restype = wintypes.HANDLE
    _k32.FindFirstStreamW.argtypes = [
        wintypes.LPCWSTR, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
    ]  # fmt: skip
    _k32.FindNextStreamW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    _k32.FindClose.argtypes = [wintypes.HANDLE]
    _k32.SetFileAttributesW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD]

    def _seen(path: Path) -> Seen:
        # Attributes only, all sharing, an existing file; also a folder.
        handle = _k32.CreateFileW(str(path), 0x80, 7, None, 3, 0x02000000, None)
        if handle == _INVALID:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            info = _BASIC_INFO()
            if not _k32.GetFileInformationByHandleEx(
                handle, 0, ctypes.byref(info), ctypes.sizeof(info)
            ):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            _k32.CloseHandle(handle)
        st = path.stat()
        streams = tuple((n, _hash(f"{path}{n}")) for n in _streams(path))
        size = 0 if path.is_dir() else st.st_size
        return Seen(
            st.st_ino, st.st_nlink, info.attributes, size,
            info.created, info.written, info.changed, streams,
        )  # fmt: skip

    def _streams(path: Path) -> list[str]:
        data = _STREAM()
        handle = _k32.FindFirstStreamW(str(path), 0, ctypes.byref(data), 0)
        if handle == _INVALID:
            if ctypes.get_last_error() != _NO_MORE:
                raise ctypes.WinError(ctypes.get_last_error())
            return []
        found = [data.name]
        while _k32.FindNextStreamW(handle, ctypes.byref(data)):
            found.append(data.name)
        _k32.FindClose(handle)
        return [name.removesuffix(":$DATA") for name in found]

    def _attributes(path: Path, attributes: int) -> None:
        if not _k32.SetFileAttributesW(str(path), attributes):
            raise ctypes.WinError(ctypes.get_last_error())


def _hash(path: str) -> str:
    with open(path.removesuffix(":"), "rb") as fh:  # noqa: PTH123 - may name a stream
        return hashlib.file_digest(fh, "sha256").hexdigest()
