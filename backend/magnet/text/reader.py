"""Reads the text of one file, without risk for Magnet (roadmap M7.4 and M7.5, D69, D70).

Magnet reads the bytes of the file and closes it at once, as for the hashes (D57): while a
file is open, its folder cannot be renamed. What is in the bytes is worked out by another
process, which is stopped when it takes too long and started again for the next file:

- documents: our own Python (``worker.py``);
- pictures, and PDF pages without text: the recognition of Windows, through Windows
  PowerShell (``pictures.ps1``, D66).

Whether the file may be read at all is asked before, with ``TextAccess.refusal``.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from magnet.core.logging import get_logger
from magnet.files.metadata import read_head, read_whole
from magnet.text.documents import Collector, DocumentText, Problem, Unreadable
from magnet.text.permission import TextKind
from magnet.text.process import TextProcess

log = get_logger(__name__)

MAX_BYTES = 50 * 1024 * 1024
PLAIN_BYTES = 1024 * 1024  # of plain text the beginning is enough
DOCUMENT_S = 30.0
PICTURE_S = 60.0  # it stops by itself after 30 s, between two pages or parts of a picture
_VENV_ENV = "__PYVENV_LAUNCHER__"
_PICTURES = (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF8", b"BM", b"II*\0", b"MM\0*")


class TextReader:
    """One file at a time. ``close`` ends the processes; the next file starts them again."""

    def __init__(
        self, documents: TextProcess | None = None, pictures: TextProcess | None = None
    ) -> None:
        self.documents = documents or document_process()
        self.pictures = pictures or picture_process()

    def read(self, path: str, kind: TextKind) -> DocumentText:
        """Raises ``Unreadable`` with the reason. Pages without text: see ``read_pages``."""
        data, more = _bytes(path, kind)
        if kind is TextKind.PICTURE:
            if not (data.startswith(_PICTURES) or (data[:4], data[8:12]) == (b"RIFF", b"WEBP")):
                raise Unreadable(Problem.OTHER_KIND)
            answer = self.pictures.ask({"kind": "picture", "pages": []}, data)
            found = Collector()
            found.add(answer["body"])
            found.cut |= answer["cut"]
            return found.done()
        answer = self.documents.ask({"kind": kind, "more": more}, data)
        return DocumentText(answer["body"], answer["cut"], tuple(answer["scanned"]))

    def read_pages(self, path: str, pages: tuple[int, ...]) -> DocumentText:
        """PDF pages that are pictures (``DocumentText.scanned``). ``scanned`` is then what
        there was no time for."""
        data, _ = _bytes(path, TextKind.PDF)
        answer = self.pictures.ask({"kind": "pdf", "pages": pages}, data)
        found = Collector()
        found.add(answer["body"])
        read = set(answer["read"])
        left = tuple(n for n in pages if n not in read)
        found.cut |= answer["cut"] and not left  # a page that was only read in part
        return found.done(left)

    def cpu_s(self) -> float:
        return self.documents.cpu_s() + self.pictures.cpu_s()

    def cancel(self) -> None:
        """Stop in the middle of a file, and read no more."""
        self.documents.cancel()
        self.pictures.cancel()

    def close(self) -> None:
        self.documents.close()
        self.pictures.close()


def document_process() -> TextProcess:
    program, env = sys.executable, dict(os.environ)
    real = getattr(sys, "_base_executable", program)
    if real != program:  # a venv: without its starter, as in launch.py (D60)
        program, env[_VENV_ENV] = real, program
    return TextProcess("documents", [program, "-m", "magnet.text.worker"], env, DOCUMENT_S)


def picture_process() -> TextProcess:
    windows = Path(os.environ.get("SYSTEMROOT", r"C:\Windows"))
    # Another PowerShell leaves the path to its own modules, which this one cannot load.
    env = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}
    command = [
        str(windows / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"),
        "-NoProfile",
        "-NonInteractive",
        "-InputFormat",
        "None",  # the script reads the input itself
        "-Command",
        Path(__file__).with_name("pictures.ps1").read_text(encoding="ascii"),
    ]
    return TextProcess("pictures", command, env, PICTURE_S)


def _bytes(path: str, kind: TextKind) -> tuple[bytes, bool]:
    try:
        size = Path(path).stat().st_size
    except OSError as exc:
        raise Unreadable(Problem.NOT_NOW) from exc
    if kind is TextKind.PLAIN:
        data, more = read_head(path, PLAIN_BYTES), size > PLAIN_BYTES
    elif size > MAX_BYTES:
        raise Unreadable(Problem.TOO_LARGE)
    else:
        data, more = read_whole(path, MAX_BYTES), False
    if data is None:
        raise Unreadable(Problem.NOT_NOW)
    return data, more
