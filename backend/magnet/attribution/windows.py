"""Which project a window belongs to (spec §5.2 table; architecture D4, D31). Pure.

One rule per kind of app, each with a starting strength (tuned in replay, M3.14):

- VS Code family: the folder (workspace) part of the default title. 0.85 when it is a
  project folder's name, 0.75 when it is the project's name or a name alias.
- JetBrains IDEs: the project part (before the en dash), the same way; a ``[path]`` shown
  there counts as a path.
- Any app: a full path inside a project folder, 0.80 (the most specific folder wins).
- File Explorer: the folder name, when it is a project folder's name, 0.60.
- Browsers: a project's repository (``owner/repo``) 0.60; a project name, folder name
  or alias as whole words 0.40.
- Other apps: the same whole words, from a document name, 0.30.

A folder called ``project`` or ``app`` is not looked for as a word: titles are full of
those. An IDE or File Explorer that shows exactly this folder still counts.

Only what the title says counts: a terminal shows a path only if its prompt or profile
puts it in the title, and the process's working directory is not recorded. Several
projects can match the same window; ``resolve`` returns all of them and the caller decides
(a window that matches two projects equally says nothing about either).
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from enum import StrEnum
from pathlib import PureWindowsPath

from magnet.attribution.types import Project
from magnet.core.observations import AliasKind, WindowObservation

VERSION = "windows-3"

IDE_FOLDER = 0.85
IDE_NAME = 0.75
PATH_IN_TITLE = 0.80
EXPLORER_FOLDER = 0.60
BROWSER_REPOSITORY = 0.60
BROWSER_NAME = 0.30  # M3.14: browsing a site is not working on it (was 0.40)
DOCUMENT_NAME = 0.30

_MIN_NAME = 3  # shorter names match too much by chance
# Folder names that say nothing about which project it is. Names the user typed always count.
_EVERYDAY = frozenset(
    [
        "api",
        "app",
        "application",
        "apps",
        "backend",
        "client",
        "code",
        "demo",
        "dev",
        "doc",
        "docs",
        "documents",
        "files",
        "folder",
        "frontend",
        "home",
        "main",
        "new",
        "perso",
        "personal",
        "project",
        "projects",
        "projet",
        "projets",
        "repo",
        "server",
        "site",
        "src",
        "test",
        "tests",
        "web",
        "website",
        "work",
        "workspace",
    ]
)

_VSCODE = {"code.exe", "code - insiders.exe", "vscodium.exe", "cursor.exe", "windsurf.exe"}
_VSCODE_SUFFIX = re.compile(
    r"\s+-\s+(?:Visual Studio Code(?: - Insiders)?|VSCodium|Cursor|Windsurf)$"
)
_JETBRAINS = {
    f"{n}64.exe"
    for n in (
        "idea",
        "pycharm",
        "webstorm",
        "rider",
        "clion",
        "goland",
        "phpstorm",
        "datagrip",
        "rubymine",
        "rustrover",
        "aqua",
        "dataspell",
    )
}
_EXPLORER = {"explorer.exe"}
_BROWSERS = {
    "firefox.exe",
    "chrome.exe",
    "msedge.exe",
    "brave.exe",
    "opera.exe",
    "vivaldi.exe",
    "librewolf.exe",
    "waterfox.exe",
    "zen.exe",
}
# Brackets end a path: JetBrains writes "project [C:\path] <en dash> file".
_PATH = re.compile(r"[A-Za-z]:\\[^\"<>|*?\[\]\r\n]*")
_REPO_URL = re.compile(r"^https?://[^/]+/([^/]+/[^/]+?)/?$")
_DECORATION = re.compile(r"^(?:[●•*]\s*)+|\s*(?:\[[^\]]*\]|\((?:Workspace|Administrator)\))\s*$")
_NAME_ALIASES = (AliasKind.NAME, AliasKind.ABBREVIATION, AliasKind.TOKEN)


class WindowRule(StrEnum):
    IDE_WORKSPACE = "ide_workspace"
    PATH = "path"
    EXPLORER_FOLDER = "explorer_folder"
    BROWSER_REPOSITORY = "browser_repository"
    BROWSER_NAME = "browser_name"
    DOCUMENT_NAME = "document_name"


@dataclass(frozen=True, slots=True)
class WindowMatch:
    project_id: int
    strength: float
    rule: WindowRule
    matched: str  # the project's name, folder, alias or path that was found (never the title)


def _key(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold().strip()


def _words(name: str) -> re.Pattern[str]:
    # A hyphen joins words in names ("atlas-web-fork" is not "atlas-web").
    return re.compile(rf"(?<![\w-]){re.escape(_key(name))}(?![\w-])")


@dataclass(frozen=True, slots=True)
class _Entry:
    project_id: int
    folders: tuple[tuple[str, str], ...]  # (key, as registered) of each folder's name
    names: tuple[tuple[str, str], ...]  # project name and name aliases (a place: aliases only)
    words: tuple[str, ...]  # what to look for in any title (a place: aliases only)
    paths: tuple[str, ...]  # folder keys, for "inside this folder"
    repositories: tuple[str, ...]  # owner/repo keys from URL aliases


def _entry(p: Project) -> _Entry:
    folders = tuple(
        (_key(n), n)
        for n in (PureWindowsPath(path).name for path in p.paths)
        if len(n) >= _MIN_NAME
    )
    names = tuple(
        (_key(n), n)
        for n in (
            *(() if p.place else (p.name,)),
            *(a.value for a in p.aliases if a.kind in _NAME_ALIASES),
        )
        if len(n.strip()) >= _MIN_NAME
    )
    repos = tuple(
        _key(m.group(1))
        for a in p.aliases
        if a.kind is AliasKind.REMOTE_URL and (m := _REPO_URL.match(a.value.strip()))
    )
    words = tuple(
        n
        for _nk, n in (*names, *(() if p.place else (f for f in folders if f[0] not in _EVERYDAY)))
    )
    return _Entry(p.id, folders, names, words, tuple(_key(x).rstrip("\\") for x in p.paths), repos)


def _clean(part: str) -> str:
    prev = None
    while prev != part:
        prev, part = part, _DECORATION.sub("", part).strip()
    return part


class WindowResolver:
    """Built once per registry; ``resolve`` is called for many windows."""

    version = VERSION

    def __init__(self, projects: tuple[Project, ...]) -> None:
        self._entries = tuple(_entry(p) for p in projects)

    def resolve(self, window: WindowObservation) -> tuple[WindowMatch, ...]:
        """Every project the window points to, strongest match per project, strongest first."""
        title = window.window_title
        if window.excluded or not title:
            return ()
        process = (window.process_name or "").casefold()
        found: list[WindowMatch] = []
        found += self._paths(title)
        if process in _VSCODE:
            found += self._ide(_vscode_workspace(title))
        elif process in _JETBRAINS:
            workspace, path = _jetbrains_project(title)
            found += self._ide(workspace)
            if path:
                found += self._paths(path)
        elif process in _EXPLORER:
            found += self._explorer(title)
        elif process in _BROWSERS:
            found += self._browser(title)
        else:
            found += self._in_words(title, DOCUMENT_NAME, WindowRule.DOCUMENT_NAME)
        best: dict[int, WindowMatch] = {}
        for m in found:
            if m.project_id not in best or m.strength > best[m.project_id].strength:
                best[m.project_id] = m
        return tuple(sorted(best.values(), key=lambda m: (-m.strength, m.project_id)))

    def _paths(self, text: str) -> list[WindowMatch]:
        out: list[WindowMatch] = []
        for raw in _PATH.findall(text):
            # A path may contain spaces, so " - more title" can follow it: try it whole,
            # then without each trailing " - " part.
            pieces = raw.split(" - ")
            for i in range(len(pieces), 0, -1):
                hit = self._inside(" - ".join(pieces[:i]))
                if hit:
                    out += hit
                    break
        return out

    def _inside(self, raw: str) -> list[WindowMatch]:
        k = _key(raw).rstrip("\\ .")
        # The most specific folder wins (a project folder inside another one's).
        hits = [
            (len(path), e.project_id, path)
            for e in self._entries
            for path in e.paths
            if k == path or k.startswith(path + "\\")
        ]
        if not hits:
            return []
        n = max(h[0] for h in hits)
        return [
            WindowMatch(pid, PATH_IN_TITLE, WindowRule.PATH, path)
            for length, pid, path in hits
            if length == n
        ]

    def _ide(self, workspace: str | None) -> list[WindowMatch]:
        if not workspace:
            return []
        k = _key(workspace)
        out: list[WindowMatch] = []
        for e in self._entries:
            folder = next((n for fk, n in e.folders if fk == k), None)
            if folder is not None:
                out.append(WindowMatch(e.project_id, IDE_FOLDER, WindowRule.IDE_WORKSPACE, folder))
                continue
            name = next((n for nk, n in e.names if nk == k), None)
            if name is not None:
                out.append(WindowMatch(e.project_id, IDE_NAME, WindowRule.IDE_WORKSPACE, name))
        return out

    def _explorer(self, title: str) -> list[WindowMatch]:
        k = _key(re.sub(r"\s+-\s+File Explorer$", "", title))
        return [
            WindowMatch(e.project_id, EXPLORER_FOLDER, WindowRule.EXPLORER_FOLDER, n)
            for e in self._entries
            for fk, n in e.folders
            if fk == k
        ]

    def _browser(self, title: str) -> list[WindowMatch]:
        k = _key(title)
        out = [
            WindowMatch(e.project_id, BROWSER_REPOSITORY, WindowRule.BROWSER_REPOSITORY, repo)
            for e in self._entries
            for repo in e.repositories
            if re.search(rf"(?<![\w./-]){re.escape(repo)}(?![\w/-])", k)
        ]
        return out + self._in_words(title, BROWSER_NAME, WindowRule.BROWSER_NAME)

    def _in_words(self, title: str, strength: float, rule: WindowRule) -> list[WindowMatch]:
        # Paths are judged as paths only: a folder name inside one is no name match.
        k = _key(_PATH.sub(" ", title))
        out: list[WindowMatch] = []
        for e in self._entries:
            for n in e.words:
                if _words(n).search(k):
                    out.append(WindowMatch(e.project_id, strength, rule, n))
                    break
        return out


def _vscode_workspace(title: str) -> str | None:
    """``[file - ]folder - Visual Studio Code`` → folder (default ``window.title``)."""
    m = _VSCODE_SUFFIX.search(title)
    if m is None:
        return None
    parts = [p for p in title[: m.start()].split(" - ") if p.strip()]
    if not parts:
        return None  # nothing open
    return _clean(parts[-1])  # with one part it is a folder or a single file


def _jetbrains_project(title: str) -> tuple[str | None, str | None]:
    """``project [path] <en dash> file`` → (project, path)."""
    head = title.split(" \u2013 ")[0]
    path = None
    m = re.search(r"\[([A-Za-z]:\\[^\]]*)\]", head)
    if m:
        path = m.group(1)
        head = head[: m.start()]
    return (_clean(head) or None, path)


def single_project(matches: tuple[WindowMatch, ...]) -> WindowMatch | None:
    """The match to use when only one answer is wanted: the strongest, if no other project
    is as strong."""
    if not matches:
        return None
    if len(matches) > 1 and matches[1].strength >= matches[0].strength:
        return None
    return matches[0]
