"""Run Alembic migrations programmatically.

``upgrade(db_path)`` is what ``magnet db upgrade`` (M0.7) and engine startup call.
"""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

from magnet.core.errors import DatabaseError
from magnet.database.engine import create_db_engine

MIGRATIONS_DIR = Path(__file__).with_name("migrations")


def _config() -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    return cfg


def head_revision() -> str:
    head = ScriptDirectory.from_config(_config()).get_current_head()
    if head is None:
        raise DatabaseError("no migrations found")
    return head


def _open(db_path: Path) -> Engine:
    try:
        return create_db_engine(db_path)
    except OSError as exc:
        raise DatabaseError(f"cannot create database folder: {exc}") from exc


def current_revision(db_path: Path) -> str | None:
    """Revision the database is at, or None if it has never been migrated."""
    engine = _open(db_path)
    try:
        with engine.connect() as conn:
            return MigrationContext.configure(conn).get_current_revision()
    except SQLAlchemyError as exc:
        raise DatabaseError(f"cannot read schema revision: {exc}") from exc
    finally:
        engine.dispose()


def _run(db_path: Path, action: str, revision: str) -> None:
    engine = _open(db_path)
    try:
        with engine.begin() as conn:
            cfg = _config()
            cfg.attributes["connection"] = conn
            if action == "upgrade":
                command.upgrade(cfg, revision)
            else:
                command.downgrade(cfg, revision)
    except SQLAlchemyError as exc:
        raise DatabaseError(f"{action} to {revision} failed: {exc}") from exc
    finally:
        engine.dispose()


def upgrade(db_path: Path, revision: str = "head") -> str | None:
    """Create the database if needed and migrate it. Returns the new revision."""
    _run(db_path, "upgrade", revision)
    return current_revision(db_path)


def downgrade(db_path: Path, revision: str) -> str | None:
    """Migrate the database down to ``revision`` (``"base"`` for empty)."""
    _run(db_path, "downgrade", revision)
    return current_revision(db_path)
