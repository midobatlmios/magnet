"""What a word is in a search query, for every part of the parser (D40, D41)."""

from __future__ import annotations

import re
from collections.abc import Iterable

# A word starts after a space or an opening mark, and ends before a space, a closing mark
# or the end. "today.pdf" is therefore one word, and "today." is "today".
WORD_START = re.compile(r"(?<![^\s,;(])[^\s,;(]")
WORD_END = r"(?=[\s,;:!?)]|\.(?:\s|$)|$)"
_QUOTED = re.compile(r'"[^"]*"')

Span = tuple[int, int]


def quoted_spans(text: str) -> list[Span]:
    """The parts in double quotes, quotes included. A quote that is never closed is only
    a character."""
    return [m.span() for m in _QUOTED.finditer(text)]


def inside(at: int, spans: Iterable[Span]) -> bool:
    return any(start <= at < end for start, end in spans)


def any_of(phrases: Iterable[str]) -> str:
    """A pattern for any of the phrases, the longest first, with any spaces between words."""
    longest_first = sorted(phrases, key=len, reverse=True)
    return "|".join(r"\s+".join(map(re.escape, p.split())) for p in longest_first)
