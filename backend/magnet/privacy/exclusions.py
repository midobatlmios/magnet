"""Exclusion matching (spec §10): which windows and files Magnet must not record.

Pure logic, no I/O: rules come in as data (from the database in practice) and
are compiled once into an immutable ``ExclusionSet``.

Rule kinds and how they match:

- ``process``      executable name, case-insensitive exact match (``KeePass.exe``)
- ``title_regex``  regular expression, case-insensitive search in the window title
- ``path``         folder prefix, case-insensitive, whole path components only
- ``extension``    file extension including the dot, case-insensitive (``.kdbx``)

Fail closed: a title pattern that is not a valid regex is matched as literal
text instead of being dropped, so a typo never silently stops an exclusion.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import PureWindowsPath

from magnet.core.logging import get_logger

log = get_logger(__name__)

PROCESS = "process"
TITLE_REGEX = "title_regex"
PATH = "path"
EXTENSION = "extension"
KINDS = frozenset({PROCESS, TITLE_REGEX, PATH, EXTENSION})


@dataclass(frozen=True, slots=True)
class ExclusionRule:
    kind: str
    pattern: str


def _norm_path(path: str) -> str:
    """Case-insensitive, separator-normalised, no trailing separator."""
    text = path.replace("/", "\\").rstrip("\\")
    return text.casefold()


def _process_name(process_name: str | None, exe_path: str | None) -> str | None:
    name = process_name or (PureWindowsPath(exe_path).name if exe_path else None)
    return name.casefold() if name else None


@dataclass(frozen=True, slots=True)
class ExclusionSet:
    """Compiled, immutable set of exclusion rules. Safe to share between threads."""

    processes: frozenset[str] = frozenset()
    title_patterns: tuple[re.Pattern[str], ...] = ()
    path_prefixes: tuple[str, ...] = ()
    extensions: frozenset[str] = frozenset()
    # Title patterns that were invalid regexes and are matched literally instead.
    literal_fallbacks: tuple[str, ...] = field(default=())

    @classmethod
    def from_rules(cls, rules: Iterable[ExclusionRule]) -> ExclusionSet:
        processes: set[str] = set()
        titles: list[re.Pattern[str]] = []
        prefixes: list[str] = []
        extensions: set[str] = set()
        fallbacks: list[str] = []
        for rule in rules:
            pattern = rule.pattern.strip()
            if not pattern:
                continue
            if rule.kind == PROCESS:
                processes.add(pattern.casefold())
            elif rule.kind == TITLE_REGEX:
                try:
                    titles.append(re.compile(pattern, re.IGNORECASE))
                except re.error:
                    log.error("invalid title exclusion regex; matching it as literal text")
                    titles.append(re.compile(re.escape(pattern), re.IGNORECASE))
                    fallbacks.append(pattern)
            elif rule.kind == PATH:
                prefixes.append(_norm_path(pattern))
            elif rule.kind == EXTENSION:
                ext = pattern.casefold()
                extensions.add(ext if ext.startswith(".") else f".{ext}")
            else:
                raise ValueError(f"unknown exclusion kind: {rule.kind!r}")
        return cls(
            processes=frozenset(processes),
            title_patterns=tuple(titles),
            path_prefixes=tuple(prefixes),
            extensions=frozenset(extensions),
            literal_fallbacks=tuple(fallbacks),
        )

    # ------------------------------------------------------------ windows

    def process_excluded(self, process_name: str | None, exe_path: str | None = None) -> bool:
        name = _process_name(process_name, exe_path)
        return name is not None and name in self.processes

    def title_excluded(self, title: str | None) -> bool:
        if not title:
            return False
        return any(p.search(title) for p in self.title_patterns)

    def window_excluded(
        self, process_name: str | None, exe_path: str | None, title: str | None
    ) -> bool:
        return self.process_excluded(process_name, exe_path) or self.title_excluded(title)

    # ------------------------------------------------------------ files

    def folder_excluded(self, path: str) -> bool:
        """True if ``path`` is an excluded folder or inside one."""
        norm = _norm_path(path)
        return any(norm == p or norm.startswith(p + "\\") for p in self.path_prefixes)

    def path_excluded(self, path: str) -> bool:
        """True if ``path`` is inside an excluded folder or has an excluded extension."""
        if self.folder_excluded(path):
            return True
        suffix = PureWindowsPath(path).suffix.casefold()
        return bool(suffix) and suffix in self.extensions
