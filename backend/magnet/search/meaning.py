"""How a search was read, in words, and a search without one of its parts (spec §7: the
parsed filters are always shown, and each can be taken away)."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from magnet.search.dates import Period
from magnet.search.parser import (
    AppFilter,
    DateFilter,
    DomainFilter,
    DownloadFilter,
    Filter,
    ParsedQuery,
    ProjectFilter,
    TypeFilter,
)
from magnet.search.query import SearchResult


def _period(period: Period) -> str:
    first, last = (d.strftime("%a %d %b %Y") for d in (period.first, period.last))
    return first if first == last else f"{first} to {last}"


def meaning(wanted: Filter, result: SearchResult) -> tuple[str, str]:
    """(kind, value), e.g. ("arrived", "Mon 14 Dec 2026 to Sun 20 Dec 2026")."""
    match wanted:
        case TypeFilter(type=name):
            return "type", name
        case DateFilter(period=period):
            return "arrived", _period(period)
        case DownloadFilter():
            return "source", "downloaded from the internet"
        case DomainFilter(domain=domain):
            return "website", domain
        case AppFilter(name=name):
            return "app in front", name
        case ProjectFilter(name=name):
            projects = " or ".join(result.projects[name])
            return "project", projects or "none has this name (see: magnet project list)"


@dataclass(frozen=True, slots=True)
class Chip:
    typed: str
    kind: str
    value: str
    without: str  # the search without it


def _cut(text: str, start: int, end: int) -> str:
    return " ".join(f"{text[:start]} {text[end:]}".split())


def _place(query: ParsedQuery, word: str) -> tuple[int, int] | None:
    """Where a searched word stands, outside of what was read as a filter."""
    rest = query.text
    for m in query.matches:
        rest = rest[: m.start] + "\0" * (m.end - m.start) + rest[m.end :]
    for typed in (f'"{word}"', word):
        at = rest.find(typed)
        if at >= 0:
            return at, at + len(typed)
    return None


def with_part(text: str, part: str) -> str:
    return " ".join(f"{text} {part}".split())


def chips(result: SearchResult) -> Iterator[Chip]:
    """Everything the search looks for, in the order it was typed; the words last."""
    query = result.query
    seen: set[str] = set()
    for m in query.matches:
        kind, value = meaning(m.filter, result)
        label = f"or {kind}" if kind in seen else kind
        seen.add(kind)
        without = _cut(query.text, m.start, m.end)
        yield Chip(query.text[m.start : m.end], label, value, without)
    for word in query.words:
        place = _place(query, word)
        yield Chip(word, "text", word, _cut(query.text, *place) if place else query.text)
