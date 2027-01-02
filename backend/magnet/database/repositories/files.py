"""File records: one write command per file change (spec §5.3 step 8, §9).

Every function here runs inside a write-queue command (one transaction). Rules:

- A file is found by **identity first** (volume serial + file ID), then by its
  path. Identity lets a file moved or renamed while Magnet wasn't looking keep
  its record and history. A path that is gone is followed by ``engine/reconcile.py``.
- Paths are matched through ``path_key`` (Python ``casefold``), because SQLite's
  ``lower()`` only folds ASCII and Windows paths are case-insensitive.
- Records are never deleted (spec §5.4): a deleted file becomes ``missing``.
- ``file_events`` is append-only; ``file_origins`` keeps one row per source and
  is refreshed when a source is read again.
- A file that probably moved to another drive (``moved_probable``, ``engine/moved.py``)
  keeps its record for itself: a new file at its old path gets one of its own.
- ``sha256`` belongs to the recorded size, modified time and identity: a change of one of
  them clears it, and ``engine/hashes.py`` computes it anew. A missing file keeps its own.

``record_present`` — run for every created or modified file — uses plain SQL on
the session's connection (same transaction) instead of ORM objects: the ORM cost
~4.8 ms of CPU per file against ~0.6 ms of SQLite work, which alone broke the
CPU target under load (M1.24, architecture D18). Afterwards the session's loaded
objects are expired, so an ORM command later in the same batch reads fresh rows.
The rarer commands (moves, deletes) stay on the ORM.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import PureWindowsPath

from sqlalchemy import and_, or_, select
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

from magnet.database.models import (
    FileEventRow,
    FileEventSource,
    FileEventType,
    FileRow,
    FileStatus,
    HashKind,
    OriginSource,
    new_public_id,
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


def _by_path(session: Session, path: str) -> FileRow | None:
    """Best record at this path: present ones first, then the most recently seen."""
    query = select(FileRow).where(
        FileRow.path_key == path_key(path), FileRow.status != FileStatus.MOVED_PROBABLE
    )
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


def _set_path(row: FileRow, path: str) -> None:
    row.current_path = path
    row.path_key = path_key(path)


_FIND_BY_IDENTITY = (
    "SELECT id, current_path, path_key, status, size, fs_modified_at FROM files "
    "WHERE volume_serial = ? AND file_id_128 = ? LIMIT 1"
)
_FIND_BY_PATH = (
    "SELECT id, current_path, path_key, status, size, fs_modified_at FROM files "
    "WHERE path_key = ? AND status != 'moved_probable' "
    "ORDER BY status != 'present', last_seen_at DESC LIMIT 1"
)
_INSERT_FILE = (
    "INSERT INTO files (public_id, volume_serial, file_id_128, original_name, current_path, "
    "path_key, size, file_type, fs_created_at, fs_modified_at, exif_capture_at, "
    "first_seen_at, last_seen_at, status, in_project_path, arrived_while_not_running, "
    "baseline) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'present', "
    # D1a: inside a registered project folder at arrival (the table has a few rows)
    "(SELECT EXISTS (SELECT 1 FROM project_paths AS p "
    "WHERE substr(?, 1, length(p.path_key) + 1) = p.path_key || '\\')), ?, ?)"
)
_UPDATE_FILE = (
    "UPDATE files SET current_path = ?, path_key = ?, last_seen_at = max(last_seen_at, ?), "
    "volume_serial = coalesce(?, volume_serial), file_id_128 = coalesce(?, file_id_128), "
    "status = 'present', moved_to_id = NULL, size = ?, file_type = ?, fs_created_at = ?, "
    "fs_modified_at = ?, "
    "exif_capture_at = coalesce(?, exif_capture_at), "
    # The right side of SET sees the row as it was before this update.
    "sha256 = CASE WHEN size IS ? AND fs_modified_at IS ? AND coalesce(?, file_id_128) "
    "IS file_id_128 THEN sha256 END, "
    "hash_kind = CASE WHEN size IS ? AND fs_modified_at IS ? AND coalesce(?, file_id_128) "
    "IS file_id_128 THEN hash_kind END WHERE id = ?"
)
_INSERT_EVENT = (
    "INSERT INTO file_events (file_id, event_type, old_path, new_path, ts, source) "
    "VALUES (?, ?, ?, ?, ?, ?)"
)
_UPSERT_ORIGIN = (
    "INSERT INTO file_origins (file_id, source, zone_id, host_url, referrer_url, tab_url, "
    "download_started_at, raw_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
    "ON CONFLICT (file_id, source) DO UPDATE SET zone_id = excluded.zone_id, "
    "host_url = excluded.host_url, referrer_url = excluded.referrer_url, "
    "tab_url = excluded.tab_url, download_started_at = excluded.download_started_at, "
    "raw_json = excluded.raw_json"
)


def record_present(
    session: Session, facts: FileFacts, kind: FileEventType, source: FileEventSource
) -> int:
    """Create or update the record for a file that exists now. Returns its id.

    Same rules as before (identity first, then path; a known identity at a new path
    is a move; a replace-save takes the new identity), in plain SQL — see the module
    docstring.
    """
    session.flush()  # earlier ORM changes in this transaction must be visible to SQL
    conn = session.connection()
    key = path_key(facts.path)
    has_identity = facts.volume_serial is not None and facts.file_id_128 is not None
    row = None
    if has_identity:
        row = conn.exec_driver_sql(
            _FIND_BY_IDENTITY, (facts.volume_serial, facts.file_id_128)
        ).first()
    same_identity = row is not None
    if row is None:
        row = conn.exec_driver_sql(_FIND_BY_PATH, (key,)).first()

    old_path: str | None = None
    if row is None:
        file_id = conn.exec_driver_sql(
            _INSERT_FILE,
            (
                new_public_id(),
                facts.volume_serial,
                facts.file_id_128,
                PureWindowsPath(facts.path).name,
                facts.path,
                key,
                facts.size,
                facts.file_type,
                facts.fs_created_at,
                facts.fs_modified_at,
                facts.exif_capture_at,
                facts.ts,
                facts.ts,
                key,
                facts.arrived_while_not_running,
                facts.baseline,
            ),
        ).lastrowid
    else:
        file_id, current_path, current_key, status, size, modified = row
        if (same_identity or not has_identity) and _unchanged(
            facts, key, current_key, status, size, modified
        ):
            # Nothing changed: a repeat report (e.g. a rescan that ran while the file
            # still waited in the gate). Seen again, but no new event (M1.25).
            conn.exec_driver_sql(
                "UPDATE files SET last_seen_at = max(last_seen_at, ?) WHERE id = ?",
                (facts.ts, file_id),
            )
            _upsert_origins(conn, file_id, facts.origins)
            session.expire_all()
            return int(file_id)
        if current_key != key:
            old_path = current_path  # same file (by identity), new place
            kind = FileEventType.MOVED
        conn.exec_driver_sql(
            _UPDATE_FILE,
            (
                facts.path,
                key,
                facts.ts,
                facts.volume_serial if has_identity else None,
                facts.file_id_128 if has_identity else None,
                facts.size,
                facts.file_type,
                facts.fs_created_at,
                facts.fs_modified_at,
                facts.exif_capture_at,
                *(facts.size, facts.fs_modified_at, facts.file_id_128) * 2,
                file_id,
            ),
        )
    conn.exec_driver_sql(
        _INSERT_EVENT, (file_id, kind.value, old_path, facts.path, facts.ts, source.value)
    )
    _upsert_origins(conn, file_id, facts.origins)
    session.expire_all()  # ORM objects loaded earlier in this batch may be stale now
    return int(file_id)


def _unchanged(
    facts: FileFacts,
    key: str,
    current_key: str,
    status: str,
    size: int | None,
    modified: int | None,
) -> bool:
    """Present at the same path with the same size and known modified time."""
    return (
        status == FileStatus.PRESENT.value
        and current_key == key
        and modified is not None
        and facts.fs_modified_at == modified
        and facts.size == size
    )


def _upsert_origins(conn: Connection, file_id: int, origins: Iterable[OriginData]) -> None:
    for o in origins:
        conn.exec_driver_sql(
            _UPSERT_ORIGIN,
            (
                file_id,
                o.source.value,
                o.zone_id,
                o.host_url,
                o.referrer_url,
                o.tab_url,
                o.download_started_at,
                json.dumps(o.raw, ensure_ascii=False, sort_keys=True) if o.raw else None,
            ),
        )


def record_moved(session: Session, old_path: str, facts: FileFacts, source: FileEventSource) -> int:
    """A rename/move seen live. Falls back to ``record_present`` if the old record is unknown."""
    row = _by_identity(session, facts.volume_serial, facts.file_id_128) or _by_path(
        session, old_path
    )
    if row is None:
        return record_present(session, facts, FileEventType.CREATED, source)
    _set_path(row, facts.path)
    row.status = FileStatus.PRESENT
    row.moved_to_id = None
    row.last_seen_at = max(row.last_seen_at, facts.ts)
    session.flush()
    _event(session, row.id, FileEventType.MOVED, facts.ts, source, old_path, facts.path)
    return row.id


def present_at(session: Session, path: str) -> list[FileRow]:
    """Every record present at ``path``, the newest first.

    More than one after a file was renamed over another: the replaced one is only
    reported as gone afterwards.
    """
    return list(
        session.scalars(
            select(FileRow)
            .where(FileRow.path_key == path_key(path), FileRow.status == FileStatus.PRESENT)
            .order_by(FileRow.last_seen_at.desc(), FileRow.id.desc())
        )
    )


def mark_missing(session: Session, row: FileRow, ts: int, source: FileEventSource) -> None:
    """The file is gone from its last path. Its record stays (spec §5.4)."""
    row.status = FileStatus.MISSING
    row.last_seen_at = max(row.last_seen_at, ts)
    session.flush()
    _event(session, row.id, FileEventType.DELETED, ts, source, old_path=row.current_path)


def mark_moved(session: Session, pairs: Iterable[tuple[int, int]]) -> int:
    """These missing files (first) are probably those on another drive (second), except
    where one of them was recorded differently in the meantime."""
    session.flush()
    conn = session.connection()
    marked = 0
    for old, new in pairs:
        marked += conn.exec_driver_sql(
            "UPDATE files SET status = 'moved_probable', moved_to_id = ? "
            "WHERE id = ? AND status = 'missing' AND EXISTS (SELECT 1 FROM files AS n "
            "WHERE n.id = ? AND n.status = 'present' AND n.sha256 = files.sha256) "
            "AND NOT EXISTS (SELECT 1 FROM files AS o WHERE o.moved_to_id = ?)",
            (new, old, new, new),
        ).rowcount
    session.expire_all()
    return marked


def record_deleted(session: Session, path: str, ts: int, source: FileEventSource) -> int | None:
    """Mark the present record at ``path`` missing (never delete it). None if unknown."""
    rows = present_at(session, path)
    if not rows:
        return None
    mark_missing(session, rows[0], ts, source)
    return rows[0].id


def refresh_in_project_path(session: Session) -> int:
    """Recompute ``in_project_path`` for every file after project folders changed.

    Judged on the path where the file **arrived** (its first event), like the insert
    above: a file moved into a project later did not arrive there. Returns how many
    files changed.
    """
    session.flush()
    conn = session.connection()
    prefixes = tuple(
        key + "\\" for (key,) in conn.exec_driver_sql("SELECT path_key FROM project_paths")
    )
    rows = conn.exec_driver_sql(
        "SELECT f.id, f.in_project_path, coalesce((SELECT e.new_path FROM file_events AS e "
        "WHERE e.file_id = f.id ORDER BY e.id LIMIT 1), f.current_path) FROM files AS f"
    ).all()
    changes = [
        (inside, file_id)
        for file_id, old, arrival in rows
        if (inside := path_key(arrival).startswith(prefixes)) != bool(old)
    ]
    if changes:
        conn.exec_driver_sql("UPDATE files SET in_project_path = ? WHERE id = ?", changes)
        session.expire_all()
    return len(changes)


@dataclass(frozen=True, slots=True)
class Unhashed:
    """A present file without a content hash, as it was recorded."""

    id: int
    path: str
    path_key: str
    size: int
    modified_ms: int


def without_hash(session: Session, seen_before: int) -> list[Unhashed]:
    """Present files that need a hash and did not change lately. Files outside projects
    come first, then the newest. All empty files are the same: they get none."""
    rows = session.execute(
        select(
            FileRow.id, FileRow.current_path, FileRow.path_key, FileRow.size, FileRow.fs_modified_at
        )
        .where(
            FileRow.sha256.is_(None),
            FileRow.status == FileStatus.PRESENT,
            FileRow.size > 0,
            FileRow.fs_modified_at.is_not(None),
            FileRow.last_seen_at <= seen_before,
        )
        .order_by(FileRow.in_project_path, FileRow.first_seen_at.desc(), FileRow.id.desc())
    )
    return [
        Unhashed(r.id, r.current_path, r.path_key, r.size or 0, r.fs_modified_at or 0) for r in rows
    ]


@dataclass(frozen=True, slots=True)
class PresentFile:
    """A present file as it was recorded."""

    id: int
    public_id: str
    path: str
    size: int
    modified_ms: int
    first_seen_ms: int


def present_in(
    session: Session, folders: Iterable[str], seen_from: int, seen_before: int
) -> list[PresentFile]:
    """Files with contents in these folders, at any depth, last seen in this time."""
    inside = [path_key(f.rstrip("\\/")) + "\\" for f in folders]
    rows = session.execute(
        select(
            FileRow.id,
            FileRow.public_id,
            FileRow.current_path,
            FileRow.size,
            FileRow.fs_modified_at,
            FileRow.first_seen_at,
        ).where(
            FileRow.status == FileStatus.PRESENT,
            FileRow.size > 0,
            FileRow.fs_modified_at.is_not(None),
            FileRow.last_seen_at >= seen_from,
            FileRow.last_seen_at <= seen_before,
            or_(
                *(
                    and_(FileRow.path_key >= key, FileRow.path_key < key[:-1] + "]")
                    for key in inside  # "]" comes right after "\"
                )
            ),
        )
    )
    return [
        PresentFile(
            r.id, r.public_id, r.current_path, r.size or 0, r.fs_modified_at or 0, r.first_seen_at
        )
        for r in rows
    ]


def set_hashes(session: Session, hashes: Iterable[tuple[Unhashed, str, HashKind]]) -> int:
    """Store them, except where the file was recorded differently in the meantime."""
    session.flush()
    conn = session.connection()
    stored = 0
    for file, sha256, kind in hashes:
        stored += conn.exec_driver_sql(
            "UPDATE files SET sha256 = ?, hash_kind = ? "
            "WHERE id = ? AND path_key = ? AND size = ? AND fs_modified_at = ?",
            (sha256, kind.value, file.id, file.path_key, file.size, file.modified_ms),
        ).rowcount
    session.expire_all()
    return stored


def any_present_in(session: Session, folder: str) -> bool:
    """True if a present file is recorded in this folder, at any depth."""
    inside = path_key(folder.rstrip("\\/")) + "\\"
    query = select(FileRow.id).where(
        FileRow.status == FileStatus.PRESENT,
        FileRow.path_key >= inside,
        FileRow.path_key < inside[:-1] + "]",  # comes right after "\"
    )
    return session.scalars(query.limit(1)).first() is not None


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
