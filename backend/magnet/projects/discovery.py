"""Look through a folder for projects (spec §5.1, roadmap M3.2).

Only looks and proposes; registering is the user's choice (M3.4). Reads folder listings
and, for submodules, the one-line ``.git`` file. Never follows links.

- A folder with a marker (``.git``, ``package.json`` …) is proposed. Markers further down
  are parts of it, not projects of their own.
- A repository inside a registered or proposed project is a sub-repository of it.
- The root itself is never proposed, nor a folder that holds a registered project or a
  watched folder such as the Desktop: everything in there would belong to it.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from magnet.files.metadata import read_head

DEFAULT_DEPTH = 4
GIT = ".git"
MARKERS = frozenset(
    {
        "package.json",
        "pyproject.toml",
        "pom.xml",
        "build.gradle",
        "build.gradle.kts",
        "cargo.toml",
        "go.mod",
    }
)
MARKER_SUFFIX = ".sln"
# Folders starting with a dot (.venv, .next, tool caches and worktrees) are skipped too.
SKIP = frozenset({"node_modules", "venv", "__pycache__", "dist", "build", "target", "bin", "obj"})


@dataclass(frozen=True, slots=True)
class Repository:
    path: str
    is_submodule: bool = False


@dataclass(slots=True)
class Proposal:
    name: str
    path: str
    markers: list[str]
    repositories: list[Repository] = field(default_factory=list)  # its own one included


@dataclass(slots=True)
class Discovery:
    proposals: list[Proposal] = field(default_factory=list)
    # project id -> repositories inside its registered folders
    repositories: dict[int, list[Repository]] = field(default_factory=dict)
    unreadable: list[str] = field(default_factory=list)


def _key(path: str) -> str:
    return os.path.normpath(path).casefold()


def _holds(outer: str, inner: str) -> bool:
    """Is ``inner`` (a key) somewhere below ``outer``?"""
    return inner.startswith(outer.rstrip(os.sep) + os.sep)


def discover(
    root: str,
    registered: Mapping[str, int],
    *,
    depth: int = DEFAULT_DEPTH,
    exclude: Iterable[str] = (),
    watched: Iterable[str] = (),
) -> Discovery:
    """``registered``: folder -> project id, archived projects included.

    ``depth`` 1 looks only at the folders directly in ``root``.
    """
    scan = _Scan(registered, depth, exclude, watched)
    root = os.path.normpath(root)
    key = _key(root)
    around = [p for p in scan.registered if p == key or _holds(p, key)]
    owner = scan.registered[max(around, key=len)] if around else None
    scan.visit(root, 0, None if owner is None else scan.repositories_of(owner))
    return scan.result


class _Scan:
    def __init__(
        self,
        registered: Mapping[str, int],
        depth: int,
        exclude: Iterable[str],
        watched: Iterable[str],
    ) -> None:
        self.registered = {_key(p): project for p, project in registered.items()}
        self._depth = depth
        self._exclude = {_key(p) for p in exclude}
        self._watched = {_key(p) for p in watched}
        self.result = Discovery()

    def repositories_of(self, project_id: int) -> list[Repository]:
        return self.result.repositories.setdefault(project_id, [])

    def visit(self, path: str, level: int, owner: list[Repository] | None) -> None:
        """``owner``: the repository list of the project around this folder, if any."""
        folders: list[os.DirEntry[str]] = []
        markers: list[str] = []
        git: os.DirEntry[str] | None = None
        try:
            with os.scandir(path) as it:
                entries = sorted(it, key=lambda e: e.name.casefold())
        except OSError:
            self.result.unreadable.append(path)
            return
        for entry in entries:
            name = entry.name.casefold()
            try:
                if entry.is_symlink() or entry.is_junction():
                    continue
                if name == GIT:
                    git = entry
                elif entry.is_dir(follow_symlinks=False):
                    folders.append(entry)
                elif name in MARKERS or name.endswith(MARKER_SUFFIX):
                    markers.append(entry.name)
            except OSError:
                continue  # vanished meanwhile
        repository = None if git is None else _repository(path, git)
        if repository is not None:
            markers.insert(0, GIT)

        key = _key(path)
        if key in self.registered:  # also inside another project: registered separately
            owner = self.repositories_of(self.registered[key])
        elif owner is None and level > 0 and markers and self._may_be_project(key):
            proposal = Proposal(Path(path).name, path, markers)
            self.result.proposals.append(proposal)
            owner = proposal.repositories
        if repository is not None and owner is not None:
            owner.append(repository)

        if level == self._depth:
            return
        for entry in folders:
            name = entry.name.casefold()
            if name in SKIP or name.startswith(".") or _key(entry.path) in self._exclude:
                continue
            self.visit(entry.path, level + 1, owner)

    def _may_be_project(self, key: str) -> bool:
        return key not in self._watched and not any(
            _holds(key, inner) for inner in (*self.registered, *self._watched)
        )


def _repository(path: str, git: os.DirEntry[str]) -> Repository | None:
    """A ``.git`` folder, or the file that submodules and worktrees have instead."""
    try:
        if git.is_dir(follow_symlinks=False):
            return Repository(path) if Path(git.path, "HEAD").is_file() else None
    except OSError:
        return None
    head = read_head(git.path, 4096) or b""  # with full sharing
    kind, _, target = head.decode("utf-8", errors="replace").partition(":")
    if kind.strip() != "gitdir":
        return None
    return Repository(path, is_submodule="/modules/" in target.replace("\\", "/"))
