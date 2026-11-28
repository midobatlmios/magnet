"""M1.13: file metadata over a fixture set of real file types."""

from __future__ import annotations

import gzip
import sqlite3
import sys
import time
import zipfile
from collections.abc import Callable
from pathlib import Path

import pytest

from magnet.files import metadata as md
from magnet.files.filetypes import CATEGORIES, EXTENSION_CATEGORY, classify, sniff
from magnet.files.metadata import read_head, read_metadata

# ------------------------------------------------------------------ fixture set


def _zip_office(path: Path, main: str) -> None:
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr(main, "<doc/>")


def _sqlite(path: Path) -> None:
    con = sqlite3.connect(path)
    con.execute("create table t (x)")
    con.commit()
    con.close()


def _bytes(data: bytes) -> Callable[[Path], object]:
    return lambda p: p.write_bytes(data)


FIXTURES: list[tuple[str, Callable[[Path], object], str, str | None]] = [
    # (file name, writer, expected category, expected signature)
    ("shot.png", _bytes(b"\x89PNG\r\n\x1a\n" + bytes(32)), "image", "png"),
    ("photo.jpg", _bytes(b"\xff\xd8\xff\xe0" + bytes(32)), "image", "jpeg"),
    ("anim.gif", _bytes(b"GIF89a" + bytes(32)), "image", "gif"),
    ("pic.webp", _bytes(b"RIFF\x00\x00\x00\x00WEBPVP8 " + bytes(16)), "image", "webp"),
    ("scan.tiff", _bytes(b"II*\x00" + bytes(32)), "image", "tiff"),
    ("iphone.heic", _bytes(b"\x00\x00\x00\x18ftypheic" + bytes(16)), "image", "heif"),
    ("logo.svg", _bytes(b"<svg xmlns='http://www.w3.org/2000/svg'/>"), "image", None),
    ("api-reference.pdf", _bytes(b"%PDF-1.7\n" + bytes(32)), "pdf", "pdf"),
    ("thesis.docx", lambda p: _zip_office(p, "word/document.xml"), "document", "zip"),
    ("budget.xlsx", lambda p: _zip_office(p, "xl/workbook.xml"), "spreadsheet", "zip"),
    ("deck.pptx", lambda p: _zip_office(p, "ppt/presentation.xml"), "presentation", "zip"),
    ("old.doc", _bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(32)), "document", "ole"),
    ("notes.md", _bytes(b"# Notes\n"), "document", None),
    ("data.csv", _bytes(b"a,b\n1,2\n"), "spreadsheet", None),
    ("backup.zip", lambda p: zipfile.ZipFile(p, "w").close(), "archive", "zip"),
    ("logs.gz", lambda p: p.write_bytes(gzip.compress(b"hello")), "archive", "gzip"),
    ("pack.7z", _bytes(b"7z\xbc\xaf\x27\x1c" + bytes(32)), "archive", "7z"),
    ("demo.mp4", _bytes(b"\x00\x00\x00\x20ftypisom" + bytes(16)), "video", "mp4"),
    ("clip.mov", _bytes(b"\x00\x00\x00\x14ftypqt  " + bytes(16)), "video", "mp4"),
    ("talk.mkv", _bytes(b"\x1a\x45\xdf\xa3" + bytes(32)), "video", "matroska"),
    ("song.mp3", _bytes(b"ID3\x03" + bytes(32)), "audio", "mp3"),
    ("voice.wav", _bytes(b"RIFF\x00\x00\x00\x00WAVEfmt " + bytes(16)), "audio", "wav"),
    ("app.py", _bytes(b"print('hi')\n"), "code", None),
    ("TaskController.java", _bytes(b"class TaskController {}\n"), "code", None),
    ("banner.psd", _bytes(b"8BPS\x00\x01" + bytes(32)), "design", "psd"),
    ("setup.exe", _bytes(b"MZ\x90\x00" + bytes(32)), "executable", "exe"),
    ("font.woff2", _bytes(b"wOF2" + bytes(32)), "font", "woff"),
    ("app.sqlite", _sqlite, "database", "sqlite"),
]


@pytest.mark.parametrize(
    ("name", "make", "category", "sig"), FIXTURES, ids=[f[0] for f in FIXTURES]
)
def test_fixture_types(
    tmp_path: Path, name: str, make: Callable[[Path], object], category: str, sig: str | None
) -> None:
    f = tmp_path / name
    make(f)
    meta = read_metadata(str(f))
    assert meta is not None
    assert meta.type.category == category
    assert meta.type.signature == sig
    assert meta.type.mismatch is False
    assert meta.type.confirmed is (sig is not None)
    assert meta.size == f.stat().st_size


# ------------------------------------------------------------------ disguised files


@pytest.mark.parametrize(
    ("name", "data", "category", "ext"),
    [
        ("invoice.png", b"%PDF-1.4\n", "pdf", "png"),  # a PDF pretending to be an image
        ("photo.jpg.exe", b"MZ\x90\x00", "executable", "exe"),  # double extension, honest bytes
        ("readme.txt", b"MZ\x90\x00", "executable", "txt"),  # executable named .txt
        ("report.pdf", b"PK\x03\x04", "archive", "pdf"),  # a zip named .pdf
    ],
)
def test_signature_beats_misleading_extension(
    tmp_path: Path, name: str, data: bytes, category: str, ext: str
) -> None:
    f = tmp_path / name
    f.write_bytes(data + bytes(16))
    meta = read_metadata(str(f))
    assert meta is not None
    assert meta.type.category == category
    assert meta.type.extension == ext
    if name != "photo.jpg.exe":
        assert meta.type.mismatch is True


def test_no_extension_uses_signature(tmp_path: Path) -> None:
    f = tmp_path / "README"
    f.write_bytes(b"%PDF-1.4" + bytes(8))
    meta = read_metadata(str(f))
    assert meta is not None and meta.type.category == "pdf" and not meta.type.mismatch


def test_unknown_extension_takes_type_from_bytes_without_mismatch(tmp_path: Path) -> None:
    """Found in the user's Downloads: a .winmd (Windows metadata, PE format)."""
    f = tmp_path / "Windows.winmd"
    f.write_bytes(b"MZ\x90\x00" + bytes(16))
    meta = read_metadata(str(f))
    assert meta is not None
    assert (meta.type.category, meta.type.mismatch) == ("executable", False)


def test_unknown_extension_and_bytes_is_other(tmp_path: Path) -> None:
    f = tmp_path / "thing.xyz"
    f.write_bytes(b"just some text")
    meta = read_metadata(str(f))
    assert meta is not None and meta.type.category == "other"


def test_empty_file_not_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    f = tmp_path / "empty.pdf"
    f.write_bytes(b"")
    monkeypatch.setattr(md, "read_head", _must_not_read)
    meta = read_metadata(str(f))
    assert meta is not None and meta.size == 0 and meta.type.category == "pdf"


# ------------------------------------------------------------------ attributes and limits


def _must_not_read(_path: str, _n: int = 16) -> bytes:
    raise AssertionError("file data must not be read")


def test_onedrive_placeholder_never_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    f = tmp_path / "cloud-only.pdf"
    f.write_bytes(b"%PDF-1.4" + bytes(64))
    monkeypatch.setattr(md, "is_placeholder", lambda _attrs: True)
    monkeypatch.setattr(md, "read_head", _must_not_read)
    meta = read_metadata(str(f))
    assert meta is not None and meta.placeholder is True
    assert meta.type.category == "pdf" and meta.type.signature is None  # from extension only


@pytest.mark.parametrize(
    ("attrs", "expected"),
    [
        (0x20, False),  # archive bit: a normal file
        (0x0040_0000, True),  # RECALL_ON_DATA_ACCESS: OneDrive online-only
        (0x0004_0020, False),  # 0x40000 = FILE_ATTRIBUTE_EA too: real downloads have it
        (0x1000, True),  # OFFLINE
        (0x0040_0020, True),
    ],
)
def test_is_placeholder(attrs: int, expected: bool) -> None:
    assert md.is_placeholder(attrs) is expected


def test_reads_only_16_bytes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    f = tmp_path / "big.bin"
    f.write_bytes(b"\x89PNG\r\n\x1a\n" + b"x" * 1_000_000)
    calls: list[int] = []
    real = md.read_head

    def spy(path: str, n: int = 16) -> bytes | None:
        calls.append(n)
        return real(path, n)

    monkeypatch.setattr(md, "read_head", spy)
    read_metadata(str(f))
    assert calls == [16]
    assert len(real(str(f))) == 16  # type: ignore[arg-type]


def test_timestamps(tmp_path: Path) -> None:
    before = int(time.time() * 1000)
    f = tmp_path / "a.txt"
    f.write_text("x", encoding="utf-8")
    meta = read_metadata(str(f))
    assert meta is not None
    assert before - 2_000 <= meta.modified_ms <= int(time.time() * 1000) + 2_000
    if sys.platform == "win32":
        assert meta.created_ms is not None
        assert abs(meta.created_ms - meta.modified_ms) < 5_000


def test_missing_and_directory_are_none(tmp_path: Path) -> None:
    assert read_metadata(str(tmp_path / "gone.txt")) is None
    assert read_metadata(str(tmp_path)) is None


def test_unicode_name(tmp_path: Path) -> None:
    f = tmp_path / "schéma – Résistances.pdf"  # noqa: RUF001
    f.write_bytes(b"%PDF-1.4" + bytes(8))
    meta = read_metadata(str(f))
    assert meta is not None and meta.type.confirmed


# ------------------------------------------------------------------ pure tables


def test_every_extension_maps_to_a_known_category() -> None:
    assert set(EXTENSION_CATEGORY.values()) <= set(CATEGORIES)


def test_sniff_unknown_and_empty() -> None:
    assert sniff(b"") is None
    assert sniff(b"plain text file") is None


def test_classify_without_bytes_uses_extension() -> None:
    v = classify(".PNG", None)
    assert (v.category, v.extension, v.confirmed, v.mismatch) == ("image", "png", False, False)


# ------------------------------------------------------------------ never interfering (Windows)


@pytest.mark.windows
def test_head_read_never_blocks_delete(tmp_path: Path) -> None:
    """Python's open() would block deletion while open; our handle shares delete."""
    import subprocess

    f = tmp_path / "busy.png"
    f.write_bytes(b"\x89PNG\r\n\x1a\n" + bytes(1_000_000))
    stop = False
    errors = 0

    def reader() -> None:
        nonlocal errors
        while not stop:
            try:
                read_head(str(f))
            except OSError:
                errors += 1

    import threading

    t = threading.Thread(target=reader)
    t.start()
    try:
        time.sleep(0.1)
        result = subprocess.run(
            [sys.executable, "-c", "import os,sys; os.remove(sys.argv[1]); print('ok')", str(f)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    finally:
        stop = True
        t.join()
    assert result.stdout.strip() == "ok", result.stderr
    assert errors == 0


@pytest.mark.windows
def test_exclusively_locked_file_still_gets_metadata(tmp_path: Path) -> None:
    from tests.windows.test_stability_real import ExclusiveWriter

    f = tmp_path / "locked.pdf"
    w = ExclusiveWriter(f)
    try:
        w.write(b"%PDF-1.4" + bytes(64))
        meta = read_metadata(str(f))  # can't read the bytes, but must not fail
    finally:
        w.close()
    assert meta is not None
    assert meta.type.category == "pdf" and meta.type.signature is None
