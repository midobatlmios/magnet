"""The numbers and lists of the first page (spec §8.2). Only reads."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass, replace
from pathlib import PureWindowsPath

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from magnet.database.models import (
    AttributionOutcome,
    AttributionRow,
    FileEventRow,
    FileEventType,
    FileRow,
    FileStatus,
    ProjectRow,
)
from magnet.engine.inbox import waiting
from magnet.projects.registry import ProjectView, list_projects
from magnet.search.history import HAPPENED, last_activity

EVENTS = 12
_LOOKED_AT = 400  # events; many saves of one file become one line
SAID = {
    FileEventType.CREATED: "New",
    FileEventType.MODIFIED: "Changed",
    FileEventType.MOVED: "Moved",
    FileEventType.RENAMED: "Renamed",
    FileEventType.DELETED: "Deleted",
}


@dataclass(frozen=True, slots=True)
class Project:
    public_id: str
    view: ProjectView
    last_activity: int | None


@dataclass(frozen=True, slots=True)
class Event:
    said: str
    file: str  # public id
    name: str
    ts: int  # the last time
    times: int


@dataclass(frozen=True, slots=True)
class Overview:
    files: int
    automatic: int
    waiting: int
    projects: tuple[Project, ...]  # the last worked on first
    events: tuple[Event, ...]  # newest first


def projects(session: Session, now_ms: int, *, archived: bool = False) -> tuple[Project, ...]:
    public = {
        r.id: r.public_id for r in session.execute(select(ProjectRow.id, ProjectRow.public_id))
    }
    found = [
        Project(public[v.id], v, last_activity(session, v.id, now_ms))
        for v in list_projects(session, archived=archived)
    ]
    return tuple(sorted(found, key=lambda p: (p.view.archived, -(p.last_activity or 0))))


def _events(session: Session, limit: int) -> tuple[Event, ...]:
    rows = session.execute(
        select(
            FileEventRow.event_type,
            FileEventRow.ts,
            func.coalesce(FileEventRow.new_path, FileEventRow.old_path).label("path"),
            FileRow.public_id,
        )
        .join(FileRow, FileRow.id == FileEventRow.file_id)
        .where(HAPPENED)
        .order_by(FileEventRow.id.desc())
        .limit(_LOOKED_AT)
    )
    seen: dict[tuple[str, str], Event] = {}
    for row in rows:
        key = (row.public_id, SAID[row.event_type])
        old = seen.get(key)
        if old is not None:
            seen[key] = replace(old, ts=max(old.ts, row.ts), times=old.times + 1)
        else:
            name = PureWindowsPath(row.path).name
            seen[key] = Event(key[1], row.public_id, name, row.ts, 1)
    # A scan can record later what happened earlier.
    return tuple(sorted(seen.values(), key=lambda e: -e.ts)[:limit])


def overview(session: Session, now_ms: int) -> Overview:
    def count(*where: object) -> int:
        return session.scalar(select(func.count()).select_from(FileRow).where(*where)) or 0  # type: ignore[arg-type]

    automatic = session.scalar(
        select(func.count())
        .select_from(AttributionRow)
        .where(
            AttributionRow.superseded_by.is_(None),
            AttributionRow.outcome == AttributionOutcome.AUTO,
        )
    )
    return Overview(
        files=count(FileRow.status == FileStatus.PRESENT),
        automatic=automatic or 0,
        waiting=waiting(session),
        projects=tuple(p for p in projects(session, now_ms) if not p.view.place),
        events=_events(session, EVENTS),
    )


def names(session: Session, file_ids: Collection[int]) -> dict[int, str]:
    """Public ids of files, for links."""
    rows = session.execute(select(FileRow.id, FileRow.public_id).where(FileRow.id.in_(file_ids)))
    return {r.id: r.public_id for r in rows}
