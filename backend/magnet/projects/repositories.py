"""The Git repositories of registered projects (spec §4.1, §5.1; roadmap M3.3).

``scan`` reads the disk (in the CLI), ``store`` writes the result (in one write command).

A repository's web address becomes an alias of the project only if the repository is one
of the project's own folders (D28). One further down may be somebody else's library, and
downloads from its page say nothing about the project.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from magnet.database.models import (
    AliasKind,
    AliasSource,
    ProjectAliasRow,
    ProjectPathRow,
    RepositoryRow,
)
from magnet.projects import git
from magnet.projects.discovery import discover

REPOSITORIES_REVISION = "0006"  # first one with the repositories table


@dataclass(frozen=True, slots=True)
class FoundRepository:
    path: str
    remote_url: str | None = None
    is_submodule: bool = False


@dataclass(slots=True)
class RepositoryScan:
    """project id (as text: it travels as JSON) -> all its repositories"""

    projects: dict[str, list[FoundRepository]] = field(default_factory=dict)


def scan(registered: Mapping[str, int], projects: Iterable[int]) -> tuple[RepositoryScan, set[int]]:
    """``registered``: every project folder -> project id. Looks only at ``projects``.

    Also returns the projects with a folder that cannot be read now (a drive that is not
    connected). They are left out of the scan, so what is stored about them stays.
    """
    result, unreadable = RepositoryScan(), set[int]()
    for project in projects:
        found: dict[str, FoundRepository] = {}
        for folder in (p for p, owner in registered.items() if owner == project):
            seen = discover(folder, registered)
            if os.path.normpath(folder) in seen.unreadable:  # not just something inside it
                unreadable.add(project)
            for r in seen.repositories.get(project, ()):
                remote = git.read(r.path).remote_url
                found[r.path.casefold()] = FoundRepository(r.path, remote, r.is_submodule)
        if project not in unreadable:
            result.projects[str(project)] = list(found.values())
    return result, unreadable


def store(session: Session, found: RepositoryScan) -> None:
    for project, repositories in found.projects.items():
        _store(session, int(project), {r.path.casefold(): r for r in repositories})


def _store(session: Session, project_id: int, found: dict[str, FoundRepository]) -> None:
    folders = set(
        session.scalars(
            select(ProjectPathRow.path_key).where(ProjectPathRow.project_id == project_id)
        )
    )
    known: dict[str, str | None] = {}  # what was stored about this project's repositories
    for row in session.scalars(select(RepositoryRow)).all():
        if row.project_id == project_id:
            known[row.path_key] = row.remote_url
        if row.project_id == project_id or row.path_key in found:  # or it moved to this project
            session.delete(row)
    session.flush()
    for r in found.values():
        session.add(
            RepositoryRow(
                project_id=project_id,
                path=r.path,
                remote_url=r.remote_url,
                is_submodule=r.is_submodule,
            )
        )

    own = {key: r.remote_url for key, r in found.items() if key in folders and r.remote_url}
    aliases = {
        a.value_key: a
        for a in session.scalars(
            select(ProjectAliasRow).where(
                ProjectAliasRow.project_id == project_id,
                ProjectAliasRow.kind == AliasKind.REMOTE_URL,
            )
        )
    }
    current = {url.casefold() for url in own.values()}
    for key, alias in aliases.items():
        if alias.source is AliasSource.DISCOVERED and key not in current:
            session.delete(alias)
    for key, url in own.items():
        # Only a new address is added: one the user removed must not come back.
        if known.get(key) != url and url.casefold() not in aliases:
            alias = ProjectAliasRow(
                project_id=project_id,
                kind=AliasKind.REMOTE_URL,
                value=url,
                source=AliasSource.DISCOVERED,
            )
            session.add(alias)
            aliases[alias.value_key] = alias
    session.flush()
