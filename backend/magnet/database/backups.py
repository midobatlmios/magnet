"""Copies of the database, and whether it is sound (spec §9; roadmap M6.5, D59).

One copy per day, named by the day, in ``<data dir>/backups``. The newest ``KEEP`` days
stay. A copy counts only after SQLite has checked it, and older ones go only when a new one
counts: a damaged database never pushes out the good copies.

A copy is a complete, single file: ``restore`` puts it back in place. The database that was
there is set aside for some days, never overwritten.

The copies are on the same disk. They help against damage and mistakes, not against a
broken or stolen disk.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
from collections.abc import Callable, Iterable
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from functools import partial
from pathlib import Path

from sqlalchemy import Engine, create_engine, event

from magnet.core.clock import ms_to_datetime
from magnet.core.errors import DatabaseError, MagnetError
from magnet.core.files import when_free
from magnet.core.logging import get_logger
from magnet.database import migrate
from magnet.database.engine import sqlite_url

log = get_logger(__name__)

KEEP = 7
FREE_BYTES = 1_000_000_000  # what must be left on the disk after a copy
_PREFIX, _REPLACED = "magnet-", "replaced-"
_STAMP = "%Y%m%d-%H%M%S"  # UTC
_LOG = ("-wal", "-shm")  # what SQLite keeps beside a database in use
_DAMAGE = (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)


class DamagedError(DatabaseError):
    """SQLite found something wrong inside the file."""

    def __init__(self, problem: str) -> None:
        self.problem = problem
        super().__init__(f"the database is damaged: {problem}")


@dataclass(frozen=True, slots=True)
class Backup:
    day: date
    path: Path

    @property
    def size(self) -> int:
        return self.path.stat().st_size


def backup_dir(data_dir: Path) -> Path:
    return data_dir / "backups"


# ------------------------------------------------------------------ is it sound?


def check(path: Path, *, full: bool = False) -> str | None:
    """None if the database is sound, else the first problem SQLite names. The quick check
    leaves out whether the indexes agree with their tables. Other failures, such as a file
    that cannot be opened, are raised: they say nothing about the content."""
    pragma = "integrity_check" if full else "quick_check"
    try:
        with closing(_read(path)) as con:
            found = str(con.execute(f"PRAGMA {pragma}(1)").fetchone()[0])
    except sqlite3.DatabaseError as exc:
        if getattr(exc, "sqlite_errorcode", 0) & 0xFF in _DAMAGE:
            return str(exc)
        raise
    return None if found == "ok" else found.splitlines()[-1]


def _read(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)


# ------------------------------------------------------------------ copies


def day_of(now_ms: int) -> date:
    return ms_to_datetime(now_ms).astimezone().date()


def backups(folder: Path) -> list[Backup]:
    """Oldest first. Files with another name are not ours and are left alone."""
    found = []
    for path in folder.glob(f"{_PREFIX}*.db"):
        try:
            found.append(Backup(date.fromisoformat(path.stem.removeprefix(_PREFIX)), path))
        except ValueError:
            continue
    return sorted(found, key=lambda b: b.day)


def create(db_path: Path, folder: Path, now_ms: int) -> Backup:
    """Copy the database as it is at one moment; the engine can go on writing. Replaces the
    copy of the same day. Raises ``DamagedError`` and keeps every copy if it is not sound."""
    folder.mkdir(parents=True, exist_ok=True)
    _remove(folder.glob(f"{_PREFIX}*.tmp*"))  # an interrupted copy
    if shutil.disk_usage(folder).free < db_path.stat().st_size + FREE_BYTES:
        raise DatabaseError("too little free space on the disk for a backup")
    day = day_of(now_ms)
    path = folder / f"{_PREFIX}{day.isoformat()}.db"
    tmp = path.with_suffix(".tmp")
    try:
        with closing(_read(db_path)) as live, closing(sqlite3.connect(tmp)) as copy:
            live.backup(copy)
            copy.execute("PRAGMA journal_mode=DELETE")  # one file, no -wal beside it
        problem = check(tmp)
        if problem is not None:
            raise DamagedError(problem)
        when_free(lambda: tmp.replace(path))
    except sqlite3.DatabaseError as exc:
        if getattr(exc, "sqlite_errorcode", 0) & 0xFF in _DAMAGE:
            raise DamagedError(str(exc)) from exc
        raise DatabaseError(f"the backup failed: {exc}") from exc
    finally:
        _remove(folder.glob(f"{tmp.name}*"))
    return Backup(day, path)


def before_upgrade(db_path: Path, folder: Path, now_ms: int) -> Backup | None:
    """A copy with the old layout, if the database is about to get a new one. Never stops the
    upgrade: that is one transaction, and not recording would be worse."""
    if not db_path.exists():
        return None
    try:
        if migrate.current_revision(db_path) in (None, migrate.head_revision()):
            return None
        return create(db_path, folder, now_ms)
    except (MagnetError, OSError):
        log.exception("no backup before the database gets its new layout")
        return None


def tidy(folder: Path, now_ms: int) -> None:
    """Keep the newest copies, and replaced databases for as many days."""
    _remove(b.path for b in backups(folder)[:-KEEP])
    oldest = ms_to_datetime(now_ms) - timedelta(days=KEEP)
    for path in folder.glob(f"{_REPLACED}*"):
        try:
            stamp = path.name[len(_REPLACED) :].split(".")[0]
            made = datetime.strptime(stamp, _STAMP).replace(tzinfo=UTC)
        except ValueError:
            continue
        if made < oldest:
            _remove([path])


def delete_all(folder: Path) -> None:
    """Every copy, also of a replaced database: what the user deletes is really gone."""
    left = 0
    for pattern in (f"{_PREFIX}*.db", f"{_PREFIX}*.tmp*", f"{_REPLACED}*"):
        for path in list(folder.glob(pattern)):
            try:
                _remove([path])
            except OSError:
                left += 1
    if left:
        raise DatabaseError(
            f"the history is still in {left} of the backups in {folder}: another program has "
            "them open. Close it, then delete the history again"
        )


def _remove(paths: Iterable[Path]) -> None:
    for path in list(paths):
        when_free(partial(path.unlink, missing_ok=True))


def open_copy(path: Path) -> Engine:
    """To change a copy, for example to clear old titles. It stays a single file."""
    engine = create_engine(sqlite_url(path), hide_parameters=True)

    @event.listens_for(engine, "connect")
    def _on_connect(connection: sqlite3.Connection, _record: object) -> None:
        connection.execute("PRAGMA secure_delete=ON")

    return engine


# ------------------------------------------------------------------ back in place


def find(folder: Path, day: str | None) -> Backup:
    """The copy of this day (``2026-12-23``), or the newest."""
    found = backups(folder)
    if not found:
        raise DatabaseError(f"there is no backup in {folder}")
    if day is None:
        return found[-1]
    for backup in found:
        if backup.day.isoformat() == day:
            return backup
    raise DatabaseError(f"there is no backup of {day} (see: magnet db backups)")


def finish_restore(db_path: Path, folder: Path, now_ms: int) -> None:
    """After a crash in ``restore``: without this the next start would find no database and
    begin an empty one. The caller holds ``magnet.lock``."""
    unfinished, ready = _restoring(db_path)
    if not db_path.exists() and ready.exists():
        moved = sorted(folder.glob(f"{_REPLACED}*.db"))
        aside = moved[-1] if moved else _aside(folder, now_ms)
        for suffix in _LOG:
            log_file, to = (p.with_name(p.name + suffix) for p in (db_path, aside))
            if log_file.exists():
                when_free(partial(log_file.replace, to))
        when_free(partial(ready.rename, db_path))
        log.warning("going back to a backup was cut off: it is finished now")
    _remove([unfinished, ready])


def _restoring(db_path: Path) -> tuple[Path, Path]:
    """The copy while it is written, and when it is complete."""
    return (
        db_path.with_name(db_path.name + ".copying"),
        db_path.with_name(db_path.name + ".restoring"),
    )


def _aside(folder: Path, now_ms: int) -> Path:
    while (path := folder / f"{_REPLACED}{ms_to_datetime(now_ms).strftime(_STAMP)}.db").exists():
        now_ms += 1000
    return path


def restore(
    db_path: Path,
    folder: Path,
    backup: Backup,
    now_ms: int,
    prepare: Callable[[Path, Path], None] = lambda copy, current: None,
) -> Path | None:
    """Put this copy in the place of the database. The caller holds ``magnet.lock``. Returns
    where the database is that was there until now. ``prepare`` may change the copy before it
    counts; it gets the paths of the copy and of the database until now."""
    problem = check(backup.path, full=True)
    if problem is not None:
        raise DatabaseError(
            f"the backup of {backup.day} is damaged too: {problem}. "
            "Take an older one (see: magnet db backups)"
        )
    finish_restore(db_path, folder, now_ms)
    unfinished, ready = _restoring(db_path)
    aside = _aside(folder, now_ms)
    undo: list[Callable[[], object]] = []
    try:
        shutil.copyfile(backup.path, unfinished)
        prepare(unfinished, db_path)
        with unfinished.open("rb+") as copy:
            os.fsync(copy.fileno())  # really on the disk before the old one goes
        unfinished.replace(ready)
        # The database first: from here until the last step it is missing, and that tells
        # ``finish_restore`` where a crash cut this off. Its log must go too: SQLite would
        # play it into the restored database.
        for suffix in ("", *_LOG):
            old, new = (p.with_name(p.name + suffix) for p in (db_path, aside))
            if old.exists():
                when_free(partial(old.rename, new))
                undo.append(partial(new.rename, old))
        ready.rename(db_path)
    except (OSError, sqlite3.Error) as exc:
        for step in reversed(undo):
            step()
        _remove([unfinished, ready])
        why = exc.strerror if isinstance(exc, OSError) else type(exc).__name__
        raise DatabaseError(
            f"nothing was changed: the database is in use by another program ({why})"
        ) from exc
    return aside if aside.exists() else None
