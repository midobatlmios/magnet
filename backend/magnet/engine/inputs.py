"""Database → ``AttributionInputs`` for one file, as of its arrival (architecture §3, D22).

Used by the replay harness now and by the live pipeline in M3, so both show the engine
the same thing. The rule is not "what has an earlier timestamp" but "what did Magnet
**know**", because some records carry a time before the moment they were made:

- ``idle_start`` is stamped at the last input but noticed ``idle_threshold`` later;
- ``suspend`` is stamped at the last check before sleep but noticed at ``resume``;
- a finished download carries the time it started.

The project registry is the current one, on purpose: replay answers "what would Magnet
decide with these projects", and labels refer to them.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from magnet.attribution import (
    Alias,
    ArrivingFile,
    AttributionInputs,
    AttributionSettings,
    FileActivity,
    Origin,
    Project,
)
from magnet.attribution.learning import ReviewFact, learn
from magnet.core.config import Settings
from magnet.core.errors import MagnetError
from magnet.core.observations import ContextEvent, WindowObservation
from magnet.database.models import (
    ContextLogRow,
    FileEventRow,
    FileEventSource,
    FileEventType,
    FileOriginRow,
    FileRow,
    ProjectAliasRow,
    ProjectPathRow,
    ProjectRow,
)
from magnet.engine.focus import focus_at
from magnet.projects.registry import is_place

_WINDOW_EVENTS = (ContextEvent.FOREGROUND, ContextEvent.TITLE_CHANGE, ContextEvent.POLL)


@dataclass(frozen=True, slots=True)
class BuiltInputs:
    inputs: AttributionInputs
    redacted_titles: int  # cleared by retention: the live engine saw more than this


def attribution_settings(settings: Settings) -> AttributionSettings:
    """What the user can change about a decision (settings page, "Advanced")."""
    return AttributionSettings(
        auto_min_score=settings.auto_min_score,
        auto_min_margin=settings.auto_min_margin,
        unsure_min_score=settings.unsure_min_score,
    )


def load_projects(session: Session) -> tuple[Project, ...]:
    """Registered projects that are not archived, main folder first."""
    paths: dict[int, list[str]] = {}
    for p in session.scalars(
        select(ProjectPathRow).order_by(ProjectPathRow.is_primary.desc(), ProjectPathRow.id)
    ):
        paths.setdefault(p.project_id, []).append(p.path)
    aliases: dict[int, list[Alias]] = {}
    for a in session.scalars(select(ProjectAliasRow).order_by(ProjectAliasRow.id)):
        aliases.setdefault(a.project_id, []).append(Alias(a.kind, a.value))
    rows = session.scalars(
        select(ProjectRow).where(ProjectRow.archived.is_(False)).order_by(ProjectRow.id)
    )
    return tuple(
        Project(
            r.id,
            r.name,
            tuple(paths.get(r.id, ())),
            tuple(aliases.get(r.id, ())),
            place=is_place(r.type),
        )
        for r in rows
    )


def build_inputs(
    session: Session,
    file: FileRow,
    projects: tuple[Project, ...],
    *,
    idle_threshold_ms: int,
    settings: AttributionSettings | None = None,
    context_delay_ms: int = 0,
    reviews: Sequence[ReviewFact] = (),
) -> BuiltInputs:
    """``context_delay_ms``: how long after the arrival the engine may still look.

    ``reviews`` (``engine.learned.load_facts``): learned associations are built from the
    ones made before this file arrived, never later (D5).
    """
    settings = settings or AttributionSettings()
    first = session.scalars(
        select(FileEventRow)
        .where(FileEventRow.file_id == file.id)
        .order_by(FileEventRow.id)
        .limit(1)
    ).first()
    if first is None:
        raise MagnetError(f"file {file.public_id} has no events")
    as_of = file.first_seen_at + context_delay_ms
    since = file.first_seen_at - settings.session_window_ms
    windows, redacted = _windows(session, since, as_of, idle_threshold_ms)
    learned = learn(reviews, file.first_seen_at)
    inputs = AttributionInputs(
        file=_arriving(session, file, first, as_of),
        projects=projects,
        windows=windows,
        file_activity=_activity(session, first, since, as_of),
        learned=learned.associations,
        learned_as_of=learned.as_of if learned.associations else None,
        focus=focus_at(session, file.first_seen_at, idle_threshold_ms),
        settings=settings,
        context_as_of=as_of,
    )
    return BuiltInputs(inputs, redacted)


def _arriving(session: Session, file: FileRow, first: FileEventRow, as_of: int) -> ArrivingFile:
    changed = session.scalars(
        select(FileEventRow.id)
        .where(
            FileEventRow.file_id == file.id,
            FileEventRow.id != first.id,
            FileEventRow.event_type == FileEventType.MODIFIED,
        )
        .limit(1)
    ).first()
    origins = session.scalars(
        select(FileOriginRow).where(FileOriginRow.file_id == file.id).order_by(FileOriginRow.source)
    )
    return ArrivingFile(
        path=first.new_path or file.current_path,
        arrived_at=file.first_seen_at,
        live=first.source is FileEventSource.WATCHER,
        file_type=file.file_type,
        size=None if changed is not None else file.size,  # only the newest size is stored
        exif_capture_at=file.exif_capture_at,
        origins=tuple(_origin(o, as_of) for o in origins),
    )


def _origin(row: FileOriginRow, as_of: int) -> Origin:
    window: WindowObservation | None = None
    try:
        raw = json.loads(row.raw_json) if row.raw_json else {}
    except ValueError:
        raw = {}
    # Before M2.3 saving a screenshot again replaced its window with a later one.
    if isinstance(raw, dict) and raw.get("window_since_ms", as_of + 1) <= as_of:
        window = WindowObservation(
            ts=int(raw["window_since_ms"]),
            event=ContextEvent.FOREGROUND,
            process_name=raw.get("process_name"),
            exe_path=raw.get("exe_path"),
            window_title=raw.get("window_title"),
        )
    return Origin(
        source=row.source,
        host_url=row.host_url,
        referrer_url=row.referrer_url,
        tab_url=row.tab_url,
        download_started_at=row.download_started_at,
        window=window,
    )


def _windows(
    session: Session, since: int, as_of: int, idle_threshold_ms: int
) -> tuple[tuple[WindowObservation, ...], int]:
    """Context from ``since`` to ``as_of``, plus the window already in front at ``since``."""
    start = session.scalar(
        select(func.max(ContextLogRow.ts)).where(
            ContextLogRow.ts < since, ContextLogRow.event.in_(_WINDOW_EVENTS)
        )
    )
    rows = session.scalars(
        select(ContextLogRow)
        .where(ContextLogRow.ts >= (since if start is None else start), ContextLogRow.ts <= as_of)
        .order_by(ContextLogRow.ts, ContextLogRow.id)
    ).all()
    last_resume = max((r.id for r in rows if r.event is ContextEvent.RESUME), default=-1)
    idle_ids = [r.id for r in rows if r.event is ContextEvent.IDLE_START]
    # The first record made after ``as_of``: what was written behind it came later still.
    later = None
    if idle_ids:
        later = session.scalar(select(func.min(ContextLogRow.id)).where(ContextLogRow.ts > as_of))

    def known(r: ContextLogRow) -> bool:
        if r.event is ContextEvent.SUSPEND:
            return r.id < last_resume  # its resume is written right behind it
        if r.event is ContextEvent.IDLE_START:
            return r.ts + idle_threshold_ms <= as_of and (later is None or r.id < later)
        return True

    used = [r for r in rows if known(r)]
    return (
        tuple(
            WindowObservation(
                ts=r.ts,
                event=r.event,
                process_name=r.process_name,
                exe_path=r.exe_path,
                pid=r.pid,
                hwnd=r.hwnd,
                window_title=r.window_title,
                idle=r.idle,
                excluded=r.excluded,
            )
            for r in used
        ),
        sum(r.title_redacted for r in used),
    )


def _activity(
    session: Session, first: FileEventRow, since: int, as_of: int
) -> tuple[FileActivity, ...]:
    """Other files changed shortly before, seen live and already written by then.

    Not what a rescan or the startup scan found: their time is when Magnet looked, not
    when the user worked.
    """
    rows = session.execute(
        select(FileEventRow.ts, FileEventRow.new_path, FileEventRow.old_path)
        .where(
            FileEventRow.id < first.id,
            FileEventRow.file_id != first.file_id,
            FileEventRow.source == FileEventSource.WATCHER,
            FileEventRow.ts >= since,
            FileEventRow.ts <= as_of,
        )
        .order_by(FileEventRow.ts, FileEventRow.id)
    )
    return tuple(FileActivity(ts, path) for ts, new, old in rows if (path := new or old))
