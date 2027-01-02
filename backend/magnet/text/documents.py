"""The words in Office files and plain text (roadmap M7.4, D69). Bytes in, text out.

A file can be made to hurt whoever opens it: a few kilobytes that unpack to gigabytes, XML
that grows when it is read. So what is unpacked is counted while it comes out (the sizes
written in the file can lie), and XML with a document type is refused: Office never writes
one. All of this runs in a process of its own (``worker.py``).

Standard library only, and nothing of Magnet: that process should start quickly.
"""

from __future__ import annotations

import codecs
import io
import re
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from enum import StrEnum
from xml.parsers import expat

MAX_CHARS = 200_000  # per file, about 60 full pages
MAX_UNPACKED = 200 * 1024 * 1024  # all parts of one Office file that are read
MAX_SHARED = 20_000_000  # characters in the list of texts of a workbook
_CHUNK = 1 << 16


class Problem(StrEnum):
    """Why there is no text. Never says anything about the content."""

    ENCRYPTED = "encrypted"  # needs a password
    DAMAGED = "damaged"
    OTHER_KIND = "other_kind"  # not what its name says
    TOO_LARGE = "too_large"  # the file, or what it unpacks to
    TOO_SLOW = "too_slow"
    TOO_MUCH = "too_much"  # memory
    NOT_NOW = "not_now"  # gone, in use, or the reading process did not work
    NOT_STARTED = "not_started"  # the reading process; no fault of this file
    NO_RECOGNISER = "no_recogniser"  # this Windows cannot read French or English pictures

    @property
    def again(self) -> bool:
        """Worth another try later. The others stay until the file changes."""
        return self in (Problem.TOO_SLOW, Problem.TOO_MUCH, Problem.NOT_NOW, Problem.NOT_STARTED)


class Unreadable(Exception):
    def __init__(self, problem: Problem) -> None:
        super().__init__(problem.value)
        self.problem = problem


@dataclass(frozen=True, slots=True)
class DocumentText:
    body: str
    cut: bool = False  # there is more in the file
    scanned: tuple[int, ...] = ()  # PDF pages from 0 without text that nobody has read yet


class Collector:
    """Pieces of text up to ``MAX_CHARS``."""

    def __init__(self) -> None:
        self._parts: list[str] = []
        self._room = MAX_CHARS
        self.cut = False

    def add(self, text: str) -> None:
        if len(text) > self._room:
            self.cut = True
        self._parts.append(text[: self._room])
        self._room -= min(len(text), self._room)

    def done(self, scanned: tuple[int, ...] = ()) -> DocumentText:
        lines = (line.strip() for line in "".join(self._parts).splitlines())
        return DocumentText("\n".join(line for line in lines if line), self.cut, scanned)


# ------------------------------------------------------------------ plain text


def plain(data: bytes, *, more: bool = False) -> DocumentText:
    """``more``: these are only the first bytes of the file."""
    text = _decoded(data)
    if "\0" in text:
        raise Unreadable(Problem.OTHER_KIND)
    found = Collector()
    found.add(text)
    found.cut |= more
    return found.done()


def _decoded(data: bytes) -> str:
    for mark, name in (
        (codecs.BOM_UTF8, "utf-8-sig"),
        (codecs.BOM_UTF16_LE, "utf-16"),
        (codecs.BOM_UTF16_BE, "utf-16"),
    ):
        if data.startswith(mark):
            return data.decode(name, errors="replace")
    try:
        # Not final: the last character may be cut in two.
        return codecs.getincrementaldecoder("utf-8")().decode(data)
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")  # older Windows programs, and Excel


# ------------------------------------------------------------------ Office

_NUMBER = re.compile(r"\d+")
_MAIN = re.compile(r"word/document\d*\.xml|ppt/slides/slide\d+\.xml|xl/worksheets/sheet\d+\.xml")
_BESIDE = re.compile(
    r"word/(header|footer)\d*\.xml|word/(footnotes|endnotes)\.xml|ppt/notesSlides/notesSlide\d+\.xml"
)


def office(data: bytes) -> DocumentText:
    """Word, Excel and PowerPoint, the formats since 2007."""
    if data.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        # A password puts the whole document into a container of the old kind.
        raise Unreadable(Problem.ENCRYPTED)
    if not data.startswith(b"PK\x03\x04"):
        raise Unreadable(Problem.OTHER_KIND)
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            return _office(_Parts(archive))
    except Unreadable:
        raise
    except Exception as exc:  # whatever a broken archive or its XML can cause
        raise Unreadable(Problem.DAMAGED) from exc


class _Parts:
    """The parts of an Office file, unpacked piece by piece and counted."""

    def __init__(self, archive: zipfile.ZipFile) -> None:
        self._archive = archive
        self._left = MAX_UNPACKED
        self.names = sorted(set(archive.namelist()), key=_in_order)

    def like(self, pattern: re.Pattern[str]) -> list[str]:
        return [n for n in self.names if pattern.fullmatch(n)]

    def read(self, name: str) -> Iterator[bytes]:
        if self._archive.getinfo(name).flag_bits & 1:
            raise Unreadable(Problem.ENCRYPTED)
        with self._archive.open(name) as part:
            while chunk := part.read(_CHUNK):
                self._left -= len(chunk)
                if self._left < 0:
                    raise Unreadable(Problem.TOO_LARGE)
                yield chunk


def _in_order(name: str) -> tuple[str, int]:
    number = _NUMBER.search(name)
    return _NUMBER.sub("", name), int(number.group()[:9]) if number else 0  # slide2 before slide10


def _office(parts: _Parts) -> DocumentText:
    main = parts.like(_MAIN)
    if not main:
        raise Unreadable(Problem.OTHER_KIND)
    found = Collector()
    if main[0].startswith("xl/"):
        shared = _shared(parts) if "xl/sharedStrings.xml" in parts.names else []
        for name in main:
            _sheet(parts, name, shared, found)
        return found.done()
    for name in main + parts.like(_BESIDE):
        _paragraphs(parts, name, found.add, lambda: found.cut)
    return found.done()


def _xml(
    chunks: Iterator[bytes],
    start: Callable[[str, dict[str, str]], None],
    end: Callable[[str], None],
    text: Callable[[str], None],
    enough: Callable[[], bool],
) -> None:
    """Names come without their prefix: ``w:t`` and ``a:t`` are both ``t``."""

    def refuse(*_: object) -> None:
        raise Unreadable(Problem.DAMAGED)

    parser = expat.ParserCreate()
    parser.buffer_text = True
    parser.StartDoctypeDeclHandler = refuse
    parser.StartElementHandler = lambda name, attrs: start(name.rpartition(":")[2], attrs)
    parser.EndElementHandler = lambda name: end(name.rpartition(":")[2])
    parser.CharacterDataHandler = text
    for chunk in chunks:
        if enough():
            return
        parser.Parse(chunk, False)
    parser.Parse(b"", True)


def _paragraphs(
    parts: _Parts, name: str, add: Callable[[str], None], enough: Callable[[], bool]
) -> None:
    """What is between ``<t>``. Deleted text (tracked changes) and field codes have other
    names. ``Fallback`` repeats a text box for old versions of Office."""
    inside = {"t": 0, "r": 0, "Fallback": 0}

    def start(tag: str, _attrs: dict[str, str]) -> None:
        if tag in inside:
            inside[tag] += 1
        elif tag in ("tab", "br", "cr") and inside["r"]:  # elsewhere a tab is a tab stop
            text("\t" if tag == "tab" else "\n", always=True)

    def end(tag: str) -> None:
        if tag in inside:
            inside[tag] -= 1
        elif tag == "p":
            text("\n", always=True)

    def text(data: str, always: bool = False) -> None:
        if (inside["t"] or always) and not inside["Fallback"]:
            add(data)

    _xml(parts.read(name), start, end, text, enough)


def _shared(parts: _Parts) -> list[str]:
    """The texts of a workbook; cells refer to them by their number."""
    texts: list[str] = []
    piece: list[str] = []
    inside = {"t": 0, "rPh": 0}  # rPh: how Japanese is read aloud
    size = 0

    def start(tag: str, _attrs: dict[str, str]) -> None:
        if tag in inside:
            inside[tag] += 1

    def end(tag: str) -> None:
        nonlocal size
        if tag in inside:
            inside[tag] -= 1
        elif tag == "si":
            texts.append("".join(piece))
            size += len(texts[-1]) + 1
            piece.clear()
            if size > MAX_SHARED:
                raise Unreadable(Problem.TOO_LARGE)

    def text(data: str) -> None:
        if inside["t"] and not inside["rPh"]:
            piece.append(data)

    _xml(parts.read("xl/sharedStrings.xml"), start, end, text, lambda: False)
    return texts


def _sheet(parts: _Parts, name: str, shared: list[str], found: Collector) -> None:
    """One line per row. Numbers as they are stored, so a date is only a number."""
    kind = ""
    piece: list[str] = []
    reading = False

    def start(tag: str, attrs: dict[str, str]) -> None:
        nonlocal kind, reading
        if tag == "c":
            kind = attrs.get("t", "n")
            piece.clear()
        elif tag in ("v", "t"):
            reading = True

    def end(tag: str) -> None:
        nonlocal reading
        if tag in ("v", "t"):
            reading = False
        elif tag == "c" and piece:
            value = "".join(piece)
            if kind == "s":
                number = int(value)
                value = shared[number] if 0 <= number < len(shared) else ""
            if kind not in ("b", "e"):  # TRUE, and errors such as #REF!
                found.add(value + "\t")
        elif tag == "row":
            found.add("\n")

    def text(data: str) -> None:
        if reading:
            piece.append(data)

    _xml(parts.read(name), start, end, text, lambda: found.cut)
