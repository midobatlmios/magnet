"""Frozen copies of the database for evaluation (architecture D2, D24; roadmap M2.4b).

Magnet clears window titles after 30 days. A snapshot keeps them, so that engines can be
compared on older files. It is made only when the user asks, stays on this PC (the folder
is git-ignored) and is never touched by retention: only the user deletes it.

A new snapshot takes titles that retention has cleared since from the older snapshots.
So with one snapshot per retention period the newest one is always complete.

The folder is the list; there is no table, so it can never disagree with the disk.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from magnet.core.clock import ms_to_datetime
from magnet.core.errors import MagnetError
from magnet.database import migrate
from magnet.launch import startup_log_path

_REPO = Path(__file__).resolve().parents[2]
# An installed Magnet keeps them with its data: an update replaces the program folder (D62).
FOLDER = (
    _REPO / "evaluation" / "recordings"
    if (_REPO / "pyproject.toml").is_file()
    else startup_log_path().parent.parent / "snapshots"
)
LATEST = "latest"
_STAMP = "%Y%m%d-%H%M%S"  # UTC


class SnapshotError(MagnetError):
    pass


@dataclass(frozen=True, slots=True)
class Snapshot:
    path: Path
    created_at: int

    @property
    def name(self) -> str:
        return self.path.stem

    @property
    def url(self) -> str:
        """SQLAlchemy URL, read-only."""
        return f"sqlite+pysqlite:///file:{self.path.as_posix()}?mode=ro&uri=true"


@dataclass(frozen=True, slots=True)
class Contents:
    files: int
    titles: int
    cleared: int  # titles that were already gone
    first_ts: int | None
    last_ts: int | None


def _read(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)


@contextmanager
def _sqlite_errors(action: str) -> Iterator[None]:
    try:
        yield
    except (sqlite3.Error, OSError) as exc:
        raise SnapshotError(f"{action}: {exc}") from exc


def snapshots(folder: Path) -> list[Snapshot]:
    """Oldest first. Files with another name are not ours and are left alone."""
    found = []
    for path in folder.glob("*.db"):
        try:
            made = datetime.strptime(path.stem, _STAMP).replace(tzinfo=UTC)
        except ValueError:
            continue
        found.append(Snapshot(path, int(made.timestamp()) * 1000))
    return sorted(found, key=lambda s: s.created_at)


def find(folder: Path, name: str) -> Snapshot:
    found = snapshots(folder)
    for s in found[-1:] if name == LATEST else found:
        if name in (LATEST, s.name):
            return s
    if not found:
        raise SnapshotError("no snapshot yet; make one: python -m magnet eval snapshot")
    raise SnapshotError(f"no snapshot {name!r} (see: python -m magnet eval list)")


def create(db_path: Path, folder: Path, now_ms: int) -> Snapshot:
    """Copy the database. Only reads it, so the engine can keep recording."""
    if not db_path.exists():
        raise SnapshotError("no database yet: the engine has not run")
    older = snapshots(folder)
    path = folder / f"{ms_to_datetime(now_ms).strftime(_STAMP)}.db"
    if path.exists():
        raise SnapshotError(f"snapshot {path.stem} already exists")
    tmp = path.with_suffix(".tmp")
    with _sqlite_errors("could not make the snapshot"):
        folder.mkdir(parents=True, exist_ok=True)
        _remove_leftovers(folder)
        try:
            with closing(_read(db_path)) as live:
                # One consistent moment, and without the free space of the original.
                live.execute("VACUUM INTO ?", (str(tmp),))
            with closing(sqlite3.connect(tmp, isolation_level=None)) as copy:
                for old in reversed(older):
                    with _sqlite_errors(f"cannot read the older snapshot {old.name}"):
                        _restore_titles(copy, old.path)
            tmp.rename(path)
        finally:
            _remove_leftovers(folder)
    return Snapshot(path, now_ms // 1000 * 1000)


def _remove_leftovers(folder: Path) -> None:
    """An interrupted copy holds titles too."""
    for path in folder.glob("*.tmp*"):  # also .tmp-journal
        path.unlink()


def _restore_titles(copy: sqlite3.Connection, old: Path) -> None:
    """Rows are matched by more than their id, in case the database was started anew."""
    copy.execute("ATTACH ? AS old", (str(old),))
    copy.execute("BEGIN")
    copy.execute(
        """
        UPDATE context_log AS c SET window_title = o.window_title, title_redacted = 0
        FROM old.context_log AS o
        WHERE c.title_redacted AND c.window_title IS NULL AND o.window_title IS NOT NULL
          AND o.id = c.id AND o.ts = c.ts AND o.process_name IS c.process_name
        """
    )
    copy.execute(
        """
        UPDATE file_origins AS c SET raw_json = o.raw_json
        FROM old.file_origins AS o
        JOIN old.files AS old_file ON old_file.id = o.file_id
        JOIN main.files AS file ON file.public_id = old_file.public_id
        WHERE c.file_id = file.id AND c.source = o.source
          AND CASE WHEN json_valid(c.raw_json) AND json_valid(o.raw_json) THEN
                json_extract(c.raw_json, '$.title_redacted')
                AND json_extract(o.raw_json, '$.window_title') IS NOT NULL
                AND json_extract(o.raw_json, '$.window_since_ms')
                    IS json_extract(c.raw_json, '$.window_since_ms')
              ELSE 0 END
        """
    )
    copy.execute("COMMIT")
    copy.execute("DETACH old")


def contents(snapshot: Snapshot) -> Contents:
    with _sqlite_errors(f"cannot read snapshot {snapshot.name}"):
        with closing(_read(snapshot.path)) as con:
            (files,) = con.execute("SELECT count(*) FROM files").fetchone()
            row = con.execute(
                "SELECT count(window_title), coalesce(sum(title_redacted), 0), min(ts), max(ts) "
                "FROM context_log"
            ).fetchone()
        return Contents(files, *row)


def prepare(snapshot: Snapshot) -> None:
    """Bring an older snapshot to the current table layout, so it stays usable."""
    with _sqlite_errors(f"cannot read snapshot {snapshot.name}"):
        with closing(_read(snapshot.path)) as con:
            (revision,) = con.execute("SELECT version_num FROM alembic_version").fetchone()
        if revision == migrate.head_revision():
            return
        migrate.upgrade(snapshot.path)
        with closing(sqlite3.connect(snapshot.path)) as con:
            con.execute("PRAGMA journal_mode=DELETE")  # one file again, no -wal next to it


def delete(snapshot: Snapshot) -> None:
    with _sqlite_errors(f"could not delete snapshot {snapshot.name}"):
        for suffix in ("-wal", "-shm", "-journal"):
            snapshot.path.with_name(snapshot.path.name + suffix).unlink(missing_ok=True)
        snapshot.path.unlink()
