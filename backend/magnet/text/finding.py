"""Finds words in the text of files, for a search (roadmap M7.7, D72).

Reads ``text.db`` beside the running engine, from ``magnet search`` too. It changes and
repairs nothing: a damaged file, one of another version, or one the engine is busy with
only means that the text cannot be searched now. The file is open for the moment of the
search, because the engine must be able to delete it.

A word finds words that begin with it, without regard to accents; one of two letters or
fewer only itself. Part of a word is not enough, unlike in file names (D68).
"""

from __future__ import annotations

import re
import sqlite3
import unicodedata
from collections.abc import Iterator, Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

from magnet.core.logging import get_logger
from magnet.text.store import VERSION

log = get_logger(__name__)

WAIT_S = 0.3  # for the engine to finish writing; nobody waits longer for a search
BEFORE, AFTER = 60, 100  # characters shown around a word
_PIECES = 2
_BEGINNING = 3  # a shorter word would be the beginning of nearly everything
_BATCH = 500


class TextBusy(Exception):
    """The text cannot be searched now. Says nothing about what was searched."""


class FileFacts(NamedTuple):
    """Must be the same in both databases."""

    public_id: str
    size: int | None
    modified: int | None


@dataclass(frozen=True, slots=True)
class Part:
    text: str
    found: bool  # one of the words


def _letters(word: str) -> list[str]:
    """The word, or the words of a quoted part, as the index has them."""
    return re.findall(r"[^\W_]+", unicodedata.normalize("NFC", word))


def _open(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=WAIT_S)
    try:
        db.execute("PRAGMA temp_store=MEMORY")
        if db.execute("PRAGMA user_version").fetchone()[0] != VERSION:
            raise TextBusy
    except BaseException:
        db.close()
        raise
    return db


def find(path: Path, words: Sequence[str]) -> list[str] | None:
    """For each word the files with it in their text, as a JSON list of row numbers of
    ``magnet.db``. Those can be out of date: ask ``pieces`` before a file is shown.
    None: there is no text on this PC. Raises ``TextBusy``."""
    if not path.exists():
        return None
    found = []
    try:
        with closing(_open(path)) as db:
            for word in words:
                letters = _letters(word)
                if not letters:
                    found.append("[]")
                    continue
                # Only letters and digits are left, in quotes: nothing is an operator.
                term = '"' + " ".join(letters) + '"'
                if len(letters[-1]) >= _BEGINNING:
                    term += "*"
                # Row numbers come from the index alone; no text is read for them.
                rows = db.execute(
                    "SELECT json_group_array(rowid) FROM words WHERE words MATCH ?", (term,)
                )
                found.append(rows.fetchone()[0])
    except (sqlite3.Error, OSError) as exc:
        raise _busy(exc) from None
    return found


def pieces(
    path: Path, files: Mapping[int, FileFacts], words: Sequence[str]
) -> dict[int, tuple[Part, ...]]:
    """A short piece of the text of these files, around the words. A text that is of another
    file, or was read before the file changed, is left out. Raises ``TextBusy``."""
    shown: dict[int, tuple[Part, ...]] = {}
    wanted = list(files)
    try:
        with closing(_open(path)) as db:
            for start in range(0, len(wanted), _BATCH):
                some = wanted[start : start + _BATCH]
                marks = ",".join("?" * len(some))
                rows = db.execute(
                    f"SELECT id, file, size, modified, body FROM texts WHERE id IN ({marks})",  # noqa: S608 - only marks
                    some,
                )
                # Closed also after an error: an open one keeps the file locked, and then
                # the engine could not delete it.
                with closing(rows):
                    for row, *facts, body in rows:
                        if FileFacts(*facts) == files[row]:
                            shown[row] = piece(body, words)
    except (sqlite3.Error, OSError) as exc:
        raise _busy(exc) from None
    return shown


def facts(path: Path) -> dict[int, FileFacts]:
    """What each file was like when it was read. Raises ``TextBusy``."""
    try:
        with closing(_open(path)) as db:
            rows = db.execute("SELECT id, file, size, modified FROM texts")
            return {row: FileFacts(*rest) for row, *rest in rows}
    except (sqlite3.Error, OSError) as exc:
        raise _busy(exc) from None


class Overview(NamedTuple):
    places: list[str]  # of the files that have text in them
    size: int  # of the whole file, in bytes


def overview(path: Path) -> Overview:
    """How much there is. Raises ``TextBusy``."""
    if not path.exists():
        return Overview([], 0)
    try:
        with closing(_open(path)) as db:
            # The length is beside the text, so no text is read for it.
            rows = db.execute(
                "SELECT place FROM texts WHERE why IS NULL AND octet_length(body) > 0"
            )
            return Overview([place for (place,) in rows], path.stat().st_size)
    except (sqlite3.Error, OSError) as exc:
        raise _busy(exc) from None


class Stored(NamedTuple):
    body: str  # empty: no text in the file
    cut: bool  # there is more in the file
    why: str | None  # why it could not be read
    unfinished: bool  # pages of a scan are still to be read


def stored(path: Path, row: int, facts: FileFacts) -> Stored | None:
    """What was read in this file as it is now. Raises ``TextBusy``."""
    if not path.exists():
        return None
    try:
        with closing(_open(path)) as db:
            found = db.execute(
                "SELECT file, size, modified, body, cut, why, pages FROM texts WHERE id = ?",
                (row,),
            ).fetchone()
    except (sqlite3.Error, OSError) as exc:
        raise _busy(exc) from None
    if found is None or FileFacts(*found[:3]) != facts:
        return None
    body, cut, why, pages = found[3:]
    return Stored(body, bool(cut), why, pages != "[]")


def _busy(exc: Exception) -> TextBusy:
    log.warning(
        "the text of files cannot be searched now",
        extra={"why": getattr(exc, "sqlite_errorname", type(exc).__name__)},
    )
    return TextBusy()


# ------------------------------------------------------------------ the short piece


@lru_cache(maxsize=1)
def _accents() -> dict[str, str]:
    """Each plain letter with all its accented forms."""
    forms: dict[str, str] = {}
    for code in (*range(0xC0, 0x250), *range(0x1E00, 0x1F00)):
        plain = _plain(chr(code))
        if len(plain) == 1 and plain != chr(code).lower():
            forms[plain] = forms.get(plain, plain) + chr(code)
    return forms


def _plain(text: str) -> str:
    split = unicodedata.normalize("NFD", text)
    return "".join(c for c in split if not unicodedata.combining(c)).lower()


def _pattern(word: str) -> re.Pattern[str] | None:
    letters = _letters(word)
    if not letters:
        return None
    accents = _accents()
    shapes = [
        "".join(f"[{accents[c]}]" if c in accents else re.escape(c) for c in _plain(one))
        for one in letters
    ]
    end = r"[^\W_]*" if len(letters[-1]) >= _BEGINNING else r"(?![^\W_])"
    return re.compile(r"(?<![^\W_])" + r"[\W_]+".join(shapes) + end, re.IGNORECASE)


def piece(body: str, words: Sequence[str]) -> tuple[Part, ...]:
    """Around the first place of each word, at most ``_PIECES`` places."""
    patterns = [p for p in map(_pattern, words) if p is not None]
    spans: list[tuple[int, int]] = []
    for pattern in patterns:
        if len(spans) == _PIECES:
            break
        first = pattern.search(body)
        if first is not None and not any(a <= first.start() and first.end() <= b for a, b in spans):
            spans.append(_around(body, first.start(), first.end()))
    parts: list[Part] = []
    end = 0
    for start, stop in sorted(spans):
        start = max(start, end)  # two that overlap become one
        if start > end or (not parts and start):
            parts.append(Part(" … " if parts else "… ", False))
        parts += _marked(body[start:stop], patterns)
        end = stop
    if parts and end < len(body):
        parts.append(Part(" …", False))
    return tuple(parts)


def _around(body: str, start: int, end: int) -> tuple[int, int]:
    """Whole words, if there are spaces nearby."""
    first, last = max(0, start - BEFORE), min(len(body), end + AFTER)
    if first:
        space = re.search(r"\s", body[first:start])
        first += space.end() if space else 0
    if last < len(body):
        tail = body[end:last]
        last = end + (len(tail.rstrip()) if body[last].isspace() else _last_space(tail))
    return first, last


def _last_space(text: str) -> int:
    kept = re.sub(r"\S*\Z", "", text).rstrip()
    return len(kept) or len(text)


def _marked(text: str, patterns: Sequence[re.Pattern[str]]) -> Iterator[Part]:
    found = sorted(m.span() for p in patterns for m in p.finditer(text))
    at = 0
    for start, end in found:
        if start < at:
            continue
        if start > at:
            yield Part(_one_line(text[at:start]), False)
        yield Part(_one_line(text[start:end]), True)
        at = end
    if at < len(text):
        yield Part(_one_line(text[at:]), False)


def _one_line(text: str) -> str:
    return re.sub(r"\s+", " ", text)
