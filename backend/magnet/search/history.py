"""What happened in a project (spec §6, roadmap M4.6, D44).

Made when it is asked for, from what is stored anyway: sessions, file events, origins,
decisions and reviews. There is no table of its own: sessions are rebuilt, decisions are
corrected and projects are merged, and a copy would go on telling the old story.

- The files of a project are the ones ``project:`` finds (``search/query.py``).
- A session, a download, a screenshot or a new file from outside the project folders is an
  entry of its own. Changes in the project folders are many and say little: those with
  nothing else in between become one entry of each kind ("40 saves").
- Files that were there before Magnet (D17) did not arrive, so only their changes count.
- What tools write in their own folders (``CACHES``) is not work on the project.

Entries hold no window titles. They name the files and the session they come from.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import PureWindowsPath

from sqlalchemy import and_, exists, func, not_, or_, select
from sqlalchemy.orm import Session, aliased

from magnet.core.observations import ContextEvent, WindowObservation
from magnet.database.models import (
    ActivitySessionRow,
    AttributionOutcome,
    ContextLogRow,
    FileEventRow,
    FileEventType,
    FileRow,
    SessionProjectRow,
)
from magnet.engine.inputs import load_projects
from magnet.projects.merge import merged
from magnet.search.parser import SCREENSHOT, app_label, app_name
from magnet.search.query import (
    Condition,
    Folder,
    FoundFile,
    details,
    in_projects,
    of_type,
    project_folders,
    project_names,
    was_downloaded,
)
from magnet.sessions.manager import Resolver, resolver_for

MIN_SESSION_MS = 60_000  # with the project in front for less, it was only a glance
PAUSE_MS = 60 * 60_000  # changes further apart than this are not one entry
SHOWN = 3  # names in one line
# Names, not "every folder with a dot": people work in .github or .claude themselves.
CACHES = (
    ".cache",
    ".gradle",
    ".hypothesis",
    ".import_linter_cache",
    ".mypy_cache",
    ".parcel-cache",
    ".pytest_cache",
    ".ruff_cache",
    ".turbo",
)

_WINDOWS = (ContextEvent.FOREGROUND, ContextEvent.TITLE_CHANGE, ContextEvent.POLL)


class Kind(StrEnum):
    SESSION = "session"
    DOWNLOAD = "download"
    SCREENSHOT = "screenshot"
    NEW = "new"  # saved outside the project folders, and linked to the project
    ADDED = "added"  # in the project folders, as are the next three
    MODIFIED = "modified"
    MOVED = "moved"
    DELETED = "deleted"


@dataclass(frozen=True, slots=True)
class Entry:
    kind: Kind
    start: int
    end: int  # the last change; the start for a single event
    names: tuple[str, ...] = ()  # of the files, in the order of their first event
    times: int = 1  # events in this entry
    apps: tuple[str, ...] = ()  # session: most used first; a new file: in front
    website: str | None = None
    decided: str | None = None  # "auto, 0.84" or "you said so"
    file_ids: tuple[int, ...] = ()
    session_id: int | None = None

    def __str__(self) -> str:
        """One line, without the time."""
        files = _list(self.names, SHOWN)
        if len(self.names) > 1:
            files = f"{len(self.names):,} files: {files}"
        apps = _list(tuple(map(app_label, self.apps)), SHOWN)
        saves = f" ({self.times:,} saves)" if self.times > len(self.names) else ""
        text = {
            Kind.SESSION: "Session started" + (f": {apps}" if apps else ""),
            Kind.DOWNLOAD: f"Downloaded {files}"
            + (f" from {self.website}" if self.website else ""),
            Kind.SCREENSHOT: f"Screenshot {files}" + (f" of {apps}" if apps else ""),
            Kind.NEW: f"New file {files}" + (f" with {apps} in front" if apps else ""),
            Kind.ADDED: f"Added {files}",
            Kind.MODIFIED: f"Modified {files}{saves}",
            Kind.MOVED: f"Moved or renamed {files}",
            Kind.DELETED: f"Deleted {files}",
        }[self.kind]
        return f"{text} ({self.decided})" if self.decided else text


@dataclass(frozen=True, slots=True)
class History:
    project: str
    entries: tuple[Entry, ...]  # oldest first
    last_activity: int | None  # ever, not only in the period


def _list(names: tuple[str, ...], most: int) -> str:
    if len(names) > most:
        return f"{', '.join(names[:most])} and {len(names) - most:,} more"
    return " and ".join([", ".join(names[:-1]), names[-1]] if len(names) > 1 else names)


# ------------------------------------------------------------------ sessions


def _apps(
    session: Session, start: int, end: int, resolver: Resolver, ids: Collection[int]
) -> tuple[str, ...]:
    """The apps in which the project was in front, most used first. None are known once
    the window titles have expired."""
    before = session.scalars(
        select(ContextLogRow)
        .where(
            ContextLogRow.ts <= start,
            ContextLogRow.event.in_((*_WINDOWS, ContextEvent.ENGINE_START)),
        )
        .order_by(ContextLogRow.ts.desc(), ContextLogRow.id.desc())
        .limit(1)
    ).all()
    during = session.scalars(
        select(ContextLogRow)
        .where(ContextLogRow.ts > start, ContextLogRow.ts < end, ContextLogRow.event.in_(_WINDOWS))
        .order_by(ContextLogRow.ts, ContextLogRow.id)
    ).all()
    rows = [*before, *during]
    used: dict[str, int] = {}
    for row, until in zip(rows, [*(r.ts for r in rows), end][1:], strict=True):
        if not row.process_name or not row.window_title:
            continue
        window = WindowObservation(
            row.ts, row.event, row.process_name, row.exe_path, window_title=row.window_title
        )
        found = resolver(window)
        if found is not None and found.project_id in ids:
            app = app_name(row.process_name)
            used[app] = used.get(app, 0) + until - max(row.ts, start)
    return tuple(sorted(used, key=lambda a: -used[a]))


def _worked_on(ids: Collection[int]) -> Condition:
    """Sessions in which one of the projects was in front long enough."""
    length = ActivitySessionRow.ended_at - ActivitySessionRow.started_at
    share = (
        select(func.sum(SessionProjectRow.share))
        .where(
            SessionProjectRow.session_id == ActivitySessionRow.id,
            SessionProjectRow.project_id.in_(ids),
        )
        .correlate(ActivitySessionRow)
        .scalar_subquery()
    )
    return and_(
        share.is_not(None),
        or_(ActivitySessionRow.ended_at.is_(None), share * length >= MIN_SESSION_MS),
    )


def _sessions(session: Session, ids: Collection[int], since: int, until: int) -> list[Entry]:
    rows = session.scalars(
        select(ActivitySessionRow).where(
            _worked_on(ids),
            ActivitySessionRow.started_at >= since,
            ActivitySessionRow.started_at < until,
        )
    ).all()
    resolver = resolver_for(load_projects(session)) if rows else None
    return [
        Entry(
            Kind.SESSION,
            row.started_at,
            end := until if row.ended_at is None else row.ended_at,
            apps=_apps(session, row.started_at, end, resolver, ids),
            session_id=row.id,
        )
        for row in rows
        if resolver is not None
    ]


# ------------------------------------------------------------------ files

_CHANGES = {
    FileEventType.MODIFIED: Kind.MODIFIED,
    FileEventType.MOVED: Kind.MOVED,
    FileEventType.RENAMED: Kind.MOVED,
    FileEventType.DELETED: Kind.DELETED,
}
_earlier = aliased(FileEventRow)
_IS_FIRST = not_(
    exists().where(_earlier.file_id == FileEventRow.file_id, _earlier.id < FileEventRow.id)
)
# A rescan can record a known file as created again, and the files that were there before
# Magnet were not created then.
HAPPENED = and_(
    or_(
        FileEventRow.event_type != FileEventType.CREATED,
        and_(_IS_FIRST, not_(FileRow.baseline)),
    ),
    *(not_(FileRow.path_key.contains(f"\\{name}\\", autoescape=True)) for name in CACHES),
)


@dataclass(frozen=True, slots=True)
class _Change:
    kind: Kind
    ts: int
    file_id: int
    name: str


def _arrival(change: _Change, file: FoundFile) -> Entry:
    if file.type == SCREENSHOT:
        kind = Kind.SCREENSHOT
    else:
        kind = Kind.DOWNLOAD if file.downloaded else Kind.NEW
    decided = "you said so" if file.reviewed else None
    if decided is None and file.outcome is AttributionOutcome.AUTO and file.score is not None:
        decided = f"auto, {file.score:.2f}"
    return Entry(
        kind,
        change.ts,
        change.ts,
        names=(change.name,),
        apps=(app_name(file.app),) if file.app and kind is not Kind.DOWNLOAD else (),
        website=file.domains[0] if file.domains else None,
        decided=decided,
        file_ids=(change.file_id,),
    )


def _files(
    session: Session,
    ids: Collection[int],
    folders: list[Folder],
    names: Mapping[int, str],
    since: int,
    until: int,
) -> tuple[list[Entry], list[_Change]]:
    """(entries of their own, changes to collapse)"""
    rows = session.execute(
        select(
            FileEventRow.event_type,
            FileEventRow.ts,
            FileEventRow.file_id,
            func.coalesce(FileEventRow.new_path, FileEventRow.old_path).label("path"),
            FileRow.path_key,
            or_(of_type(SCREENSHOT), was_downloaded()).label("from_outside"),
        )
        .join(FileRow, FileRow.id == FileEventRow.file_id)
        .where(
            in_projects(ids, folders),
            FileEventRow.ts >= since,
            FileEventRow.ts < until,
            HAPPENED,
        )
        .order_by(FileEventRow.ts, FileEventRow.id)
    ).all()
    own = tuple(f.inside for f in folders if f.project_id in ids)
    arrivals: list[_Change] = []
    changes: list[_Change] = []
    for row in rows:
        kind = _CHANGES.get(row.event_type, Kind.ADDED)
        change = _Change(kind, row.ts, row.file_id, PureWindowsPath(row.path).name)
        alone = kind is Kind.ADDED and (row.from_outside or not row.path_key.startswith(own))
        (arrivals if alone else changes).append(change)
    found = details(session, [a.file_id for a in arrivals], folders, names)
    return [_arrival(a, f) for a, f in zip(arrivals, found, strict=True)], changes


@dataclass(slots=True)
class _Group:
    start: int
    end: int
    times: int = 0
    names: dict[int, str] = field(default_factory=dict)  # file → its newest name


def _collapse(entries: list[Entry], changes: list[_Change]) -> list[Entry]:
    """Changes with no entry in between, and no long pause, become one entry a kind."""
    out: list[Entry] = []
    groups: dict[Kind, _Group] = {}

    def close() -> None:
        out.extend(
            Entry(
                kind,
                g.start,
                g.end,
                names=tuple(g.names.values()),
                times=g.times,
                file_ids=tuple(g.names),
            )
            for kind, g in groups.items()
        )
        groups.clear()

    waiting = iter(sorted(entries, key=lambda e: e.start))
    following = next(waiting, None)
    for change in changes:
        while following is not None and following.start <= change.ts:
            close()
            out.append(following)
            following = next(waiting, None)
        if groups and change.ts - max(g.end for g in groups.values()) > PAUSE_MS:
            close()
        group = groups.setdefault(change.kind, _Group(change.ts, change.ts))
        group.end = change.ts
        group.times += 1
        group.names[change.file_id] = change.name
    close()
    if following is not None:
        out += [following, *waiting]
    return sorted(out, key=lambda e: e.start)  # stable: a session stays before its changes


# ------------------------------------------------------------------ the history


def _last_activity(
    session: Session, ids: Collection[int], folders: list[Folder], now: int
) -> int | None:
    file = session.scalar(
        select(func.max(FileEventRow.ts))
        .join(FileRow, FileRow.id == FileEventRow.file_id)
        .where(in_projects(ids, folders), HAPPENED)
    )
    worked = session.scalar(
        select(func.max(func.coalesce(ActivitySessionRow.ended_at, now))).where(_worked_on(ids))
    )
    return max((t for t in (file, worked) if t is not None), default=None)


def _with_merged(project_id: int, gone: Mapping[int, int]) -> set[int]:
    """Decisions keep the project they named, so one merged into it counts too (D29)."""
    return {project_id} | {old for old, into in gone.items() if into == project_id}


def last_activity(session: Session, project_id: int, now: int) -> int | None:
    ids = _with_merged(project_id, merged(session))
    return _last_activity(session, ids, project_folders(session), now)


def history(session: Session, project_id: int, since: int, until: int) -> History:
    """The entries that start from ``since`` up to, not including, ``until`` (now, or
    earlier)."""
    gone = merged(session)
    names = project_names(session, gone)
    folders = project_folders(session)
    ids = _with_merged(project_id, gone)
    own, changes = _files(session, ids, folders, names, since, until)
    entries = _collapse([*_sessions(session, ids, since, until), *own], changes)
    return History(names[project_id], tuple(entries), _last_activity(session, ids, folders, until))
