"""File records: one write command per file change (spec §5.3 step 8, §9).

Every function here runs inside a write-queue command (one transaction). Rules:

- A file is found by **identity first** (volume serial + file ID), then by its
  path. Identity lets a file moved or renamed while Magnet wasn't looking keep
  its record and history (full reconciliation is M6.1).
- Paths are matched through ``path_key`` (Python ``casefold``), because SQLite's
  ``lower()`` only folds ASCII and Windows paths are case-insensitive.
- Records are never deleted (spec §5.4): a deleted file becomes ``missing``.
- ``file_events`` is append-only; ``file_origins`` keeps one row per source and
  is refreshed when a source is read again.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import PureWindowsPath

from sqlalchemy import select
from sqlalchemy.orm import Session

from magnet.database.models import (
    FileEventRow,
    FileEventSource,
    FileEventType,
    FileOriginRow,
    FileRow,
    FileStatus,
    OriginSource,
)


def path_key(path: str) -> str:
    return path.casefold()


@dataclass(frozen=True, slots=True)
class OriginData:
    source: OriginSource
    zone_id: int | None = None
    host_url: str | None = None
    referrer_url: str | None = None
    tab_url: str | None = None
    download_started_at: int | None = None
    raw: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class FileFacts:
    """Everything known about a file at the moment it is recorded."""

    path: str
    ts: int  # arrival time (or detection time for rescan/startup/baseline)
    size: int | None = None
    file_type: str | None = None
    fs_created_at: int | None = None
    fs_modified_at: int | None = None
    exif_capture_at: int | None = None
    volume_serial: int | None = None  # already mapped for SQLite (signed)
    file_id_128: bytes | None = None
    arrived_while_not_running: bool = False
    baseline: bool = False
    origins: tuple[OriginData, ...] = ()


def _by_identity(session: Session, serial: int | None, file_id: bytes | None) -> FileRow | None:
    if serial is None or file_id is None:
        return None
    return session.scalars(
        select(FileRow).where(FileRow.volume_serial == serial, FileRow.file_id_128 == file_id)
    ).first()


def _by_path(session: Session, path: str, *, present_only: bool = False) -> FileRow | None:
    """Best record at this path: present ones first, then the most recently seen."""
    query = select(FileRow).where(FileRow.path_key == path_key(path))
    if present_only:
        query = query.where(FileRow.status == FileStatus.PRESENT)
    return session.scalars(
        query.order_by(FileRow.status != FileStatus.PRESENT, FileRow.last_seen_at.desc())
    ).first()


def _event(
    session: Session,
    file_id: int,
    kind: FileEventType,
    ts: int,
    source: FileEventSource,
    old_path: str | None = None,
    new_path: str | None = None,
) -> None:
    session.add(
        FileEventRow(
            file_id=file_id,
            event_type=kind,
            old_path=old_path,
            new_path=new_path,
            ts=ts,
            source=source,
        )
    )


def _origins(session: Session, file_id: int, origins: Iterable[OriginData]) -> None:
    for o in origins:
        row = session.scalars(
            select(FileOriginRow).where(
                FileOriginRow.file_id == file_id, FileOriginRow.source == o.source
            )
        ).first()
        if row is None:
            row = FileOriginRow(file_id=file_id, source=o.source)
            session.add(row)
        row.zone_id = o.zone_id
        row.host_url = o.host_url
        row.referrer_url = o.referrer_url
        row.tab_url = o.tab_url
        row.download_started_at = o.download_started_at
        row.raw_json = json.dumps(o.raw, ensure_ascii=False, sort_keys=True) if o.raw else None


def _set_path(row: FileRow, path: str) -> None:
    row.current_path = path
    row.path_key = path_key(path)


def record_present(
    session: Session, facts: FileFacts, kind: FileEventType, source: FileEventSource
) -> int:
    """Create or update the record for a file that exists now. Returns its id."""
    row = _by_identity(session, facts.volume_serial, facts.file_id_128) or _by_path(
        session, facts.path
    )
    old_path: str | None = None
    if row is None:
        row = FileRow(
            original_name=PureWindowsPath(facts.path).name,
            first_seen_at=facts.ts,
            last_seen_at=facts.ts,
            arrived_while_not_running=facts.arrived_while_not_running,
            baseline=facts.baseline,
            volume_serial=facts.volume_serial,
            file_id_128=facts.file_id_128,
        )
        _set_path(row, facts.path)
        session.add(row)
    else:
        if row.path_key != path_key(facts.path):
            old_path = row.current_path  # same file (by identity), new place
            kind = FileEventType.MOVED
        _set_path(row, facts.path)
        row.last_seen_at = max(row.last_seen_at, facts.ts)
        if facts.volume_serial is not None and facts.file_id_128 is not None:
            # A replace-save gives the path a new identity; follow it.
            row.volume_serial, row.file_id_128 = facts.volume_serial, facts.file_id_128
    row.status = FileStatus.PRESENT
    row.size = facts.size
    row.file_type = facts.file_type
    row.fs_created_at = facts.fs_created_at
    row.fs_modified_at = facts.fs_modified_at
    if facts.exif_capture_at is not None:
        row.exif_capture_at = facts.exif_capture_at
    session.flush()
    _event(session, row.id, kind, facts.ts, source, old_path=old_path, new_path=facts.path)
    _origins(session, row.id, facts.origins)
    return row.id


def record_moved(session: Session, old_path: str, facts: FileFacts, source: FileEventSource) -> int:
    """A rename/move seen live. Falls back to ``record_present`` if the old record is unknown."""
    row = _by_identity(session, facts.volume_serial, facts.file_id_128) or _by_path(
        session, old_path
    )
    if row is None:
        return record_present(session, facts, FileEventType.CREATED, source)
    _set_path(row, facts.path)
    row.status = FileStatus.PRESENT
    row.last_seen_at = max(row.last_seen_at, facts.ts)
    session.flush()
    _event(session, row.id, FileEventType.MOVED, facts.ts, source, old_path, facts.path)
    return row.id


def record_deleted(session: Session, path: str, ts: int, source: FileEventSource) -> int | None:
    """Mark the present record at ``path`` missing (never delete it). None if unknown."""
    row = _by_path(session, path, present_only=True)
    if row is None:
        return None
    row.status = FileStatus.MISSING
    row.last_seen_at = max(row.last_seen_at, ts)
    session.flush()
    _event(session, row.id, FileEventType.DELETED, ts, source, old_path=path)
    return row.id


def present_under(session: Session, folder: str) -> dict[str, tuple[int, int]]:
    """Recorded present files under ``folder``: path -> (size, mtime in ns, ms precision)."""
    prefix = path_key(folder.rstrip("\\/"))
    rows = session.execute(
        select(FileRow.current_path, FileRow.path_key, FileRow.size, FileRow.fs_modified_at).where(
            FileRow.status == FileStatus.PRESENT,
            FileRow.path_key >= prefix,
            FileRow.path_key < prefix + "\U0010ffff",  # index-friendly prefix range
        )
    )
    out: dict[str, tuple[int, int]] = {}
    for path, key, size, mtime_ms in rows:
        if key == prefix or key.startswith(prefix + "\\"):
            out[path] = (size or 0, (mtime_ms or 0) * 1_000_000)
    return out
