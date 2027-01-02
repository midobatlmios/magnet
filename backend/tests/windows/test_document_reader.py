"""M7.4: documents are read in a process of their own. Whatever a file does there, Magnet
goes on, and the next file is read."""

from __future__ import annotations

import ctypes
import subprocess
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from magnet.text import reader as module
from magnet.text.documents import Problem, Unreadable
from magnet.text.permission import TextKind
from magnet.text.process import TextProcess
from magnet.text.reader import TextReader
from tests import documents as make
from tests.documents import ENGLISH, FRENCH, paragraph

pytestmark = pytest.mark.windows
READY = "import sys, time; o = sys.stdout.buffer; o.write(b'ready\\n'); o.flush(); "


@pytest.fixture
def reader() -> Iterator[TextReader]:
    reader = TextReader()
    yield reader
    reader.close()


def put(folder: Path, name: str, data: bytes) -> str:
    (folder / name).write_bytes(data)
    return str(folder / name)


def problem(reader: TextReader, path: str, kind: TextKind) -> Problem:
    with pytest.raises(Unreadable) as found:
        reader.read(path, kind)
    return found.value.problem


def python(code: str, timeout_s: float, **more: int) -> TextReader:
    """A process for documents that runs this code."""
    real = module.document_process()
    return TextReader(
        TextProcess("test", [real.command[0], "-c", code], real._env, timeout_s, **more)
    )


def test_good_and_bad_files_one_after_the_other(reader: TextReader, tmp_path: Path) -> None:
    good = put(tmp_path, "a.pdf", make.pdf(FRENCH))
    found = reader.read(good, TextKind.PDF)
    assert found.body == FRENCH and not found.scanned and not found.cut
    first = reader.documents.pid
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
    assert reader.documents.pid == first is not None  # none of them cost the process
    assert reader.pictures.pid is None  # not started, because nothing needed it
    (tmp_path / "a.pdf").rename(tmp_path / "b.pdf")  # and no file is held open


def test_what_is_not_even_sent(
    reader: TextReader, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(module, "MAX_BYTES", 10)
    assert problem(reader, put(tmp_path, "a.pdf", b"%PDF-" * 3), TextKind.PDF) is Problem.TOO_LARGE
    assert problem(reader, str(tmp_path / "no.pdf"), TextKind.PDF) is Problem.NOT_NOW
    assert reader.documents.pid is None
    monkeypatch.setattr(module, "PLAIN_BYTES", 4)
    found = reader.read(put(tmp_path, "a.txt", b"abcdef"), TextKind.PLAIN)
    assert (found.body, found.cut) == ("abcd", True)


def test_a_process_that_hangs_is_stopped(tmp_path: Path) -> None:
    path = put(tmp_path, "a.txt", b"text")
    reader = python(READY + "time.sleep(60)", 0.5)
    start = time.monotonic()
    assert problem(reader, path, TextKind.PLAIN) is Problem.TOO_SLOW
    assert time.monotonic() - start < 20
    assert reader.documents.pid is None
    real = module.document_process()
    reader.documents.command, reader.documents.timeout_s = real.command, real.timeout_s
    assert reader.read(path, TextKind.PLAIN).body == "text"  # the same file, later
    reader.close()


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        (READY + "sys.exit(1)", Problem.NOT_NOW),  # perhaps because of this file
        ("raise SystemExit(1)", Problem.NOT_STARTED),
        ("print('something else')", Problem.NOT_STARTED),
    ],
)
def test_a_process_that_ends_or_does_not_start(
    tmp_path: Path, code: str, expected: Problem
) -> None:
    reader = python(code, 5.0)
    big = put(tmp_path, "a.txt", b"x" * 500_000)  # more than fits into the pipe
    for _ in range(2):
        assert problem(reader, big, TextKind.PLAIN) is expected
        assert reader.documents.pid is None


def test_cpu_time_is_counted_and_cancelling_is_quick(tmp_path: Path) -> None:
    code = (
        READY + "t = time.process_time()\nwhile time.process_time() - t < 0.5: pass\ntime.sleep(60)"
    )
    reader = python(code, 50.0)
    assert reader.cpu_s() == 0
    threading.Timer(3.0, reader.cancel).start()
    start = time.monotonic()
    path = put(tmp_path, "a.txt", b"x")
    assert problem(reader, path, TextKind.PLAIN) is Problem.NOT_NOW
    assert time.monotonic() - start < 20
    assert reader.cpu_s() > 0.3  # also of a process that ended
    assert problem(reader, path, TextKind.PLAIN) is Problem.NOT_NOW  # no new one is started
    assert reader.documents.pid is None
    reader.close()


def test_memory_is_limited(tmp_path: Path) -> None:
    """The real loop with a smaller limit, and a file that wants more."""
    code = (
        "from magnet.text import worker; "
        "worker.plain = lambda data, more: bytearray(400_000_000); worker.main()"
    )
    reader = python(code, 30.0, max_memory=200_000_000)
    assert problem(reader, put(tmp_path, "a.txt", b"x"), TextKind.PLAIN) is Problem.TOO_MUCH
    assert reader.documents.pid is None  # the next file starts with empty memory


def test_without_the_limits_nothing_is_read(
    reader: TextReader, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("magnet.text.process._Job.around", lambda *_: None)
    assert problem(reader, put(tmp_path, "a.txt", b"x"), TextKind.PLAIN) is Problem.NOT_STARTED
    assert reader.documents.pid is None


def test_the_process_ends_with_magnet(reader: TextReader, tmp_path: Path) -> None:
    reader.read(put(tmp_path, "a.txt", b"x"), TextKind.PLAIN)
    child = reader.documents._process
    assert child is not None and child.stdin is not None
    child.stdin.close()  # what Windows does when Magnet is gone, however it ended
    assert child.wait(10) == 0
    path = put(tmp_path, "b.txt", b"again")
    assert reader.read(path, TextKind.PLAIN).body == "again"  # and a new one is started


def test_a_hanging_process_ends_with_magnet(tmp_path: Path) -> None:
    """Magnet, here a Python of its own, is killed while the other process hangs."""
    hanging = READY + "time.sleep(60)"
    code = (
        "import sys, threading, time; from magnet.text.process import TextProcess; import os; "
        f"p = TextProcess('t', [sys.argv[1], '-c', {hanging!r}], os.environ, 50.0); "
        "threading.Thread(target=p.ask, args=({}, b''), daemon=True).start()\n"
        "while p.pid is None or p._job is None: time.sleep(0.01)\n"
        "print(p.pid, flush=True); time.sleep(60)"
    )
    command = module.document_process()
    magnet = subprocess.Popen(
        [command.command[0], "-c", code, command.command[0]],
        env=command._env,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert magnet.stdout is not None
    kernel = ctypes.WinDLL("kernel32")
    kernel.OpenProcess.restype = ctypes.c_void_p
    child = ctypes.c_void_p(kernel.OpenProcess(0x00100000, False, int(magnet.stdout.readline())))
    assert child.value and kernel.WaitForSingleObject(child, 0) == 0x102  # it runs
    magnet.kill()
    magnet.wait()
    magnet.stdout.close()
    assert kernel.WaitForSingleObject(child, 10_000) == 0  # it ended
    kernel.CloseHandle(child)
