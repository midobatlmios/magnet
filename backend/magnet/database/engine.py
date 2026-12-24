"""SQLAlchemy engine for Magnet's single SQLite file (spec §9 conventions).

Every connection gets: WAL journal, foreign keys ON, synchronous=NORMAL, a
5-second busy timeout and secure_delete (privacy: cleared data is zeroed).
pysqlite's own implicit transaction handling is turned off and replaced with an
explicit ``BEGIN``, which is SQLAlchemy's documented recipe for correct SQLite
transactions (including transactional DDL in migrations).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.engine import Connection

BUSY_TIMEOUT_MS = 5000

PRAGMAS = (
    "PRAGMA journal_mode=WAL",
    "PRAGMA foreign_keys=ON",
    "PRAGMA synchronous=NORMAL",
    f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}",
    # Zero freed bytes, so a cleared window title (retention, M1.22) is really gone
    # from the file rather than left in free space.
    "PRAGMA secure_delete=ON",
)


def sqlite_url(db_path: Path) -> str:
    return f"sqlite+pysqlite:///{db_path.as_posix()}"


def read_only_url(db_path: Path) -> str:
    """For ``sqlalchemy.create_engine``: reading beside the running engine."""
    return f"sqlite+pysqlite:///file:{db_path.as_posix()}?mode=ro&uri=true"


def create_db_engine(db_path: Path, *, echo: bool = False) -> Engine:
    """Create an engine for ``db_path``, creating its folder if needed."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    # An error names the statement, not its values: they are file names and titles.
    engine = create_engine(sqlite_url(db_path), echo=echo, hide_parameters=True)
    _install_listeners(engine)
    return engine


def empty_wal(db: Engine) -> bool:
    """Fold the write-ahead log into the main file and empty it, so that what was deleted
    is not left in it. Best effort: a busy reader can make it partial (False).

    It locks out the writer: while the engine runs, only through ``WriteQueue.alone``."""
    raw = db.raw_connection()  # no transaction around it: a checkpoint cannot run in one
    try:
        busy = raw.cursor().execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
    finally:
        raw.close()
    return not busy


def _install_listeners(engine: Engine) -> None:
    @event.listens_for(engine, "connect")
    def _on_connect(dbapi_connection: sqlite3.Connection, _record: Any) -> None:
        # Let SQLAlchemy, not pysqlite, decide when transactions begin.
        dbapi_connection.isolation_level = None
        cursor = dbapi_connection.cursor()
        try:
            for pragma in PRAGMAS:
                cursor.execute(pragma)
        finally:
            cursor.close()

    @event.listens_for(engine, "begin")
    def _on_begin(connection: Connection) -> None:
        connection.exec_driver_sql("BEGIN")
