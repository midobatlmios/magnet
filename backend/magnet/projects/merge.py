"""Merge two projects into one, keeping both histories (spec §5.1, roadmap M3.4, D29).

Folders, aliases and repositories move to the project that stays. The other one is kept,
archived and marked as merged, because labels and (from M3.11) decisions refer to it and
are never rewritten. Whoever reads those asks ``merged`` where the project went.
"""

from __future__ import annotations

from sqlalchemy import inspect, select, update
from sqlalchemy.orm import Session

from magnet.core.errors import MagnetError
from magnet.database.models import (
    AliasKind,
    AliasSource,
    ProjectAliasRow,
    ProjectMergeRow,
    ProjectPathRow,
    ProjectRow,
    RepositoryRow,
)
from magnet.database.repositories.files import refresh_in_project_path

MERGES_REVISION = "0007"


def merged(session: Session) -> dict[int, int]:
    """Merged project -> the project it is part of now (never itself a merged one)."""
    if not inspect(session.connection()).has_table(ProjectMergeRow.__tablename__):
        return {}  # the running engine has not updated the database yet
    rows = session.execute(select(ProjectMergeRow.project_id, ProjectMergeRow.into_id))
    return {project: into for project, into in rows}


def merge(session: Session, source_id: int, into_id: int, now_ms: int) -> int:
    gone = merged(session)
    source, into = session.get(ProjectRow, source_id), session.get(ProjectRow, into_id)
    if source is None or into is None or {source_id, into_id} & gone.keys():
        raise MagnetError("one of these projects does not exist (any more)")
    if source is into:
        raise MagnetError("a project cannot be merged into itself")
    if into.archived:
        raise MagnetError(f"{into.name!r} is archived; unarchive it first")

    has_folder = session.scalar(
        select(ProjectPathRow.id).where(ProjectPathRow.project_id == into_id).limit(1)
    )
    for path in session.scalars(
        select(ProjectPathRow).where(ProjectPathRow.project_id == source_id)
    ).all():
        if has_folder is not None:
            path.is_primary = False  # the project that stays keeps its main folder
        path.project_id = into_id
    session.execute(
        update(RepositoryRow)
        .where(RepositoryRow.project_id == source_id)
        .values(project_id=into_id)
    )
    _move_aliases(session, source, into_id)

    session.execute(
        update(ProjectMergeRow).where(ProjectMergeRow.into_id == source_id).values(into_id=into_id)
    )
    session.add(ProjectMergeRow(project_id=source_id, into_id=into_id, merged_at=now_ms))
    source.archived = True
    source.updated_at = into.updated_at = now_ms
    activity = [t for t in (source.last_activity_at, into.last_activity_at) if t is not None]
    into.last_activity_at = max(activity, default=None)
    refresh_in_project_path(session)
    return into_id


def _move_aliases(session: Session, source: ProjectRow, into_id: int) -> None:
    known = {
        (kind, key)
        for kind, key in session.execute(
            select(ProjectAliasRow.kind, ProjectAliasRow.value_key).where(
                ProjectAliasRow.project_id == into_id
            )
        )
    }
    for alias in session.scalars(
        select(ProjectAliasRow).where(ProjectAliasRow.project_id == source.id)
    ).all():
        if (alias.kind, alias.value_key) in known:
            session.delete(alias)
        else:
            alias.project_id = into_id
            known.add((alias.kind, alias.value_key))
    if (AliasKind.NAME, source.name.casefold()) not in known:  # its old name still means it
        session.add(
            ProjectAliasRow(
                project_id=into_id,
                kind=AliasKind.NAME,
                value=source.name,
                source=AliasSource.USER,
            )
        )
    session.flush()
