"""M7.5: text from pictures and scanned PDFs, with the recognition of Windows."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from magnet.text import reader as module
from magnet.text.documents import DocumentText, Problem, Unreadable
from magnet.text.permission import TextKind
from magnet.text.process import TextProcess
from magnet.text.reader import TextReader
from tests import documents as make
from tests.documents import ENGLISH
from tests.pictures import LINES, WORDS, picture, saved, scan, turned

pytestmark = pytest.mark.windows
PICTURE = TextKind.PICTURE


@pytest.fixture(scope="module")
def reader() -> Iterator[TextReader]:
    reader = TextReader()
    yield reader
    reader.close()


def put(folder: Path, name: str, data: bytes) -> str:
    (folder / name).write_bytes(data)
    return str(folder / name)


def problem(reader: TextReader, path: str, kind: TextKind = PICTURE) -> Problem:
    with pytest.raises(Unreadable) as found:
        reader.read(path, kind)
    return found.value.problem


@pytest.mark.parametrize("kind", ["PNG", "JPEG", "GIF", "BMP", "TIFF", "WEBP"])
def test_each_kind_of_picture(reader: TextReader, tmp_path: Path, kind: str) -> None:
    path = put(tmp_path, f"a.{kind}", saved(picture(), kind))
    assert reader.read(path, PICTURE) == DocumentText("\n".join(LINES))
    Path(path).rename(tmp_path / "b")  # not held open


def test_dark_screenshot_photo_and_scan(reader: TextReader, tmp_path: Path) -> None:
    for name, data in {
        "dark.png": saved(picture(ink="#d0d0d0", paper="#1e1e1e")),
        "phone.jpg": turned(picture((3000, 2000))),
        "scan.png": saved(scan(*LINES)),
    }.items():
        found = set(reader.read(put(tmp_path, name, data), PICTURE).body.split())
        assert len(WORDS - found) <= 1, (name, WORDS - found)


def test_more_than_windows_takes_at_once(reader: TextReader, tmp_path: Path) -> None:
    """Over 10,000 pixels; one line is exactly where the first part ends."""
    tall = picture((800, 12_000), places=((40, 40), (40, 3_980), (40, 11_900)))
    found = reader.read(put(tmp_path, "tall.png", saved(tall)), PICTURE)
    assert set(LINES) <= set(found.body.splitlines()) and not found.cut
    wide = picture((11_000, 900), places=((40, 40), (4_200, 400), (10_300, 800)))
    found = reader.read(put(tmp_path, "wide.jpg", turned(wide)), PICTURE)
    assert set(LINES) <= set(found.body.splitlines())


def test_pages_of_a_fax(reader: TextReader, tmp_path: Path) -> None:
    pages = [picture(lines=(line,)) for line in LINES]
    found = reader.read(put(tmp_path, "a.tif", saved(pages[0], "TIFF", *pages[1:])), PICTURE)
    assert found == DocumentText("\n".join(LINES))


def test_pictures_that_are_refused(reader: TextReader, tmp_path: Path) -> None:
    good = put(tmp_path, "good.png", saved(picture()))
    reader.read(good, PICTURE)
    first = reader.pictures.pid
    whole = saved(picture())
    for name, data, expected in (
        ("program.png", b"MZ\x90\x00", Problem.OTHER_KIND),
        ("empty.png", b"", Problem.OTHER_KIND),
        ("half.png", whole[:40], Problem.DAMAGED),
        ("huge.png", saved(picture((10_001, 10_001))), Problem.TOO_LARGE),
    ):
        assert problem(reader, put(tmp_path, name, data)) is expected, name
        assert reader.read(good, PICTURE).body == "\n".join(LINES)
    assert reader.read(put(tmp_path, "i.png", saved(picture((16, 16)))), PICTURE).body == ""
    assert reader.pictures.pid == first is not None


def test_a_scanned_pdf(reader: TextReader, tmp_path: Path) -> None:
    pages = [scan(line) for line in LINES]
    found = reader.read(put(tmp_path, "a.pdf", saved(pages[0], "PDF", *pages[1:])), TextKind.PDF)
    assert len(WORDS - set(found.body.split())) <= 1
    assert found.scanned == () and not found.cut


def test_a_pdf_with_text_and_an_empty_page(reader: TextReader, tmp_path: Path) -> None:
    found = reader.read(put(tmp_path, "a.pdf", make.pdf(ENGLISH, "", "- 3 -")), TextKind.PDF)
    assert found.body.startswith(ENGLISH) and found.scanned == ()


# ------------------------------------------------------------------ a helper that fails


def broken(code: str, timeout_s: float = 20.0) -> TextReader:
    real = module.picture_process()
    command = [*real.command[:-1], code]
    return TextReader(pictures=TextProcess("test", command, real._env, timeout_s))


def test_a_helper_that_hangs_is_stopped_and_the_file_read_later(tmp_path: Path) -> None:
    path = put(tmp_path, "a.png", saved(picture()))
    reader = broken('[Console]::Out.Write("ready`n"); Start-Sleep 60', 1.0)
    refused = problem(reader, path)
    assert refused is Problem.TOO_SLOW and refused.again
    assert reader.pictures.pid is None
    real = module.picture_process()
    reader.pictures.command, reader.pictures.timeout_s = real.command, real.timeout_s
    assert reader.read(path, PICTURE).body == "\n".join(LINES)
    reader.close()


def test_a_windows_without_recognition(tmp_path: Path) -> None:
    reader = broken('[Console]::Out.Write("no recogniser`n")')
    refused = problem(reader, put(tmp_path, "a.png", saved(picture())))
    assert refused is Problem.NO_RECOGNISER and not refused.again
    # A PDF keeps the text it has, and says which page is missing.
    found = reader.read(put(tmp_path, "a.pdf", make.pdf(ENGLISH, "")), TextKind.PDF)
    assert found == DocumentText(ENGLISH, cut=True, scanned=(1,))
    only = put(tmp_path, "b.pdf", make.pdf(""))
    assert problem(reader, only, TextKind.PDF) is Problem.NO_RECOGNISER
    reader.close()
