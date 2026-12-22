from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import IntegrityError

from magnet.core.config import load_settings
from magnet.core.errors import DatabaseError
from magnet.database import migrate
from magnet.database.engine import create_db_engine
from magnet.database.models import Base, is_mapped


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "data" / "magnet.db"


@pytest.fixture
def engine(db_path: Path) -> Iterator[Engine]:
    eng = create_db_engine(db_path)
    yield eng
    eng.dispose()


def tables(db_path: Path) -> set[str]:
    eng = create_db_engine(db_path)
    try:
        return set(inspect(eng).get_table_names())
    finally:
        eng.dispose()


def test_pragmas_applied(engine: Engine, db_path: Path) -> None:
    with engine.connect() as conn:
        assert conn.exec_driver_sql("PRAGMA journal_mode").scalar() == "wal"
        assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
        assert conn.exec_driver_sql("PRAGMA synchronous").scalar() == 1  # NORMAL
        assert conn.exec_driver_sql("PRAGMA busy_timeout").scalar() == 5000
    assert db_path.parent.is_dir()


def test_transactions_roll_back(engine: Engine) -> None:
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE t (x INTEGER)")
    with pytest.raises(RuntimeError), engine.begin() as conn:
        conn.exec_driver_sql("INSERT INTO t VALUES (1)")
        raise RuntimeError("abort")
    with engine.connect() as conn:
        assert conn.exec_driver_sql("SELECT count(*) FROM t").scalar() == 0


def test_foreign_keys_enforced(engine: Engine) -> None:
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE p (id INTEGER PRIMARY KEY)")
        conn.exec_driver_sql("CREATE TABLE c (id INTEGER PRIMARY KEY, p_id INTEGER REFERENCES p)")
    with pytest.raises(IntegrityError), engine.begin() as conn:
        conn.exec_driver_sql("INSERT INTO c (p_id) VALUES (99)")


def test_upgrade_creates_tables(db_path: Path) -> None:
    assert migrate.current_revision(db_path) is None
    assert migrate.upgrade(db_path) == migrate.head_revision()
    assert {"settings", "engine_state", "alembic_version"} <= tables(db_path)


def test_upgrade_is_idempotent(db_path: Path) -> None:
    migrate.upgrade(db_path)
    assert migrate.upgrade(db_path) == migrate.head_revision()


def test_downgrade_and_upgrade_round_trip(db_path: Path) -> None:
    migrate.upgrade(db_path)
    assert migrate.downgrade(db_path, "base") is None
    assert tables(db_path) <= {"alembic_version"}
    assert migrate.upgrade(db_path) == migrate.head_revision()
    assert {"settings", "engine_state"} <= tables(db_path)


def test_models_match_migrations(db_path: Path) -> None:
    """Fails if a model changed without a migration (autogenerate would find a diff)."""
    migrate.upgrade(db_path)
    eng = create_db_engine(db_path)
    try:
        with eng.connect() as conn:
            context = MigrationContext.configure(conn, opts={"include_name": is_mapped})
            diff = compare_metadata(context, Base.metadata)
    finally:
        eng.dispose()
    assert diff == []


def test_data_survives_upgrade(db_path: Path) -> None:
    migrate.upgrade(db_path)
    eng = create_db_engine(db_path)
    try:
        with eng.begin() as conn:
            conn.execute(text("INSERT INTO engine_state (key, value) VALUES ('k', 'v')"))
        migrate.upgrade(db_path)
        with eng.connect() as conn:
            assert conn.execute(text("SELECT value FROM engine_state")).scalar() == "v"
    finally:
        eng.dispose()


def test_default_location_from_settings(isolated_env: Path) -> None:
    db = load_settings().db_path
    migrate.upgrade(db)
    assert db == isolated_env / "Magnet" / "magnet.db"
    assert db.is_file()


def test_unicode_path(tmp_path: Path) -> None:
    db = tmp_path / "Technique Résistances" / "magnet.db"
    assert migrate.upgrade(db) == migrate.head_revision()


def test_unusable_path_raises_database_error(tmp_path: Path) -> None:
    blocker = tmp_path / "file.txt"
    blocker.write_text("x", encoding="utf-8")
    with pytest.raises(DatabaseError):
        migrate.upgrade(blocker / "magnet.db")  # parent is a file
