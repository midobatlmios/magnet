"""M7.4: documents are read in a process of their own. Whatever a file does there, Magnet
goes on, and the next file is read."""

from __future__ import annotations

import subprocess
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from magnet.text import reader as module
from magnet.text.documents import Problem, Unreadable
from magnet.text.permission import TextKind
from magnet.text.reader import DocumentReader
from tests import documents as make
from tests.documents import ENGLISH, FRENCH, paragraph

pytestmark = pytest.mark.windows
READY = "import sys, time; o = sys.stdout.buffer; o.write(b'ready\\n'); o.flush(); "


@pytest.fixture
def reader() -> Iterator[DocumentReader]:
    reader = DocumentReader()
    yield reader
    reader.close()


def put(folder: Path, name: str, data: bytes) -> str:
    (folder / name).write_bytes(data)
    return str(folder / name)


def problem(reader: DocumentReader, path: str, kind: TextKind) -> Problem:
    with pytest.raises(Unreadable) as found:
        reader.read(path, kind)
    return found.value.problem


def process(reader: DocumentReader) -> subprocess.Popen[bytes]:
    assert reader._process is not None
    return reader._process


def test_good_and_bad_files_one_after_the_other(reader: DocumentReader, tmp_path: Path) -> None:
    good = put(tmp_path, "a.pdf", make.pdf(FRENCH, ""))
    found = reader.read(good, TextKind.PDF)
    assert found.body == FRENCH and found.scanned == (1,) and not found.cut
    first = process(reader).pid
    word = put(tmp_path, "a.docx", make.docx(paragraph(ENGLISH)))
    assert reader.read(word, TextKind.OFFICE).body == ENGLISH
    assert reader.read(put(tmp_path, "a.txt", FRENCH.encode()), TextKind.PLAIN).body == FRENCH

    bad = {
        "bomb.docx": (make.zip_bomb(), TextKind.OFFICE, Problem.TOO_LARGE),
        "xml.docx": (make.xml_bomb(), TextKind.OFFICE, Problem.DAMAGED),
        "half.pdf": (make.pdf(ENGLISH)[:150], TextKind.PDF, Problem.DAMAGED),
        "locked.pdf": (make.locked_pdf(make.pdf(ENGLISH), "x"), TextKind.PDF, Problem.ENCRYPTED),
        "program.txt": (b"MZ\x00", TextKind.PLAIN, Problem.OTHER_KIND),
    }
    for name, (data, kind, expected) in bad.items():
        assert problem(reader, put(tmp_path, name, data), kind) is expected, name
        assert reader.read(good, TextKind.PDF).body == FRENCH
    assert process(reader).pid == first  # none of them cost the process
    (tmp_path / "a.pdf").rename(tmp_path / "b.pdf")  # and no file is held open


def test_what_is_not_even_sent(
    reader: DocumentReader, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(module, "MAX_BYTES", 10)
    assert problem(reader, put(tmp_path, "a.pdf", b"%PDF-" * 3), TextKind.PDF) is Problem.TOO_LARGE
    assert problem(reader, str(tmp_path / "no.pdf"), TextKind.PDF) is Problem.NOT_NOW
    assert reader._process is None
    monkeypatch.setattr(module, "PLAIN_BYTES", 4)
    found = reader.read(put(tmp_path, "a.txt", b"abcdef"), TextKind.PLAIN)
    assert (found.body, found.cut) == ("abcd", True)


def test_a_process_that_hangs_is_stopped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = put(tmp_path, "a.txt", b"text")
    reader = DocumentReader(0.5, ("-c", READY + "time.sleep(60)"))
    try:
        start = time.monotonic()
        assert problem(reader, path, TextKind.PLAIN) is Problem.TOO_SLOW
        assert time.monotonic() - start < 20
        assert reader._process is None
        monkeypatch.setattr(reader, "_worker", module.WORKER)
        monkeypatch.setattr(reader, "_timeout", 30.0)
        assert reader.read(path, TextKind.PLAIN).body == "text"
    finally:
        reader.close()


@pytest.mark.parametrize(
    "code", [READY + "sys.exit(1)", "raise SystemExit(1)", "print('something else')"]
)
def test_a_process_that_ends_or_does_not_start(tmp_path: Path, code: str) -> None:
    reader = DocumentReader(5.0, ("-c", code))
    big = put(tmp_path, "a.txt", b"x" * 500_000)  # more than fits into the pipe
    for _ in range(2):
        assert problem(reader, big, TextKind.PLAIN) is Problem.NOT_NOW
        assert reader._process is None


def test_memory_is_limited(tmp_path: Path) -> None:
    """The real loop with a smaller limit, and a file that wants more."""
    code = (
        "from magnet.text import worker; worker.MAX_MEMORY = 200_000_000; "
        "worker.plain = lambda data, more: bytearray(400_000_000); worker.main()"
    )
    reader = DocumentReader(30.0, ("-c", code))
    assert problem(reader, put(tmp_path, "a.txt", b"x"), TextKind.PLAIN) is Problem.TOO_MUCH
    assert reader._process is None  # the next file starts with empty memory


def test_the_process_ends_with_magnet(reader: DocumentReader, tmp_path: Path) -> None:
    reader.read(put(tmp_path, "a.txt", b"x"), TextKind.PLAIN)
    child = process(reader)
    assert child.stdin is not None
    child.stdin.close()  # what Windows does when Magnet is gone, however it ended
    assert child.wait(10) == 0
    path = put(tmp_path, "b.txt", b"again")
    assert reader.read(path, TextKind.PLAIN).body == "again"  # and a new one is started
