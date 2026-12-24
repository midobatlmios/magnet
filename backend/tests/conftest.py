"""Shared test fixtures."""

from __future__ import annotations

import os
import shutil
import sqlite3
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from tests.demo import Demo
from tests.guard import guard
from tests.web import NOW, Browser


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Skip ``@pytest.mark.windows`` tests when not running on Windows."""
    if sys.platform == "win32":
        return
    skip = pytest.mark.skip(reason="needs Windows")
    for item in items:
        if "windows" in item.keywords:
            item.add_marker(skip)


sys.addaudithook(guard.listen)


@pytest.fixture(autouse=True)
def _only_magnets_own_files() -> Iterator[None]:
    """M6.9: no test may see Magnet change a file that is not its own."""
    guard.found.clear()
    yield
    assert not guard.found, "a user's file:\n" + "\n".join(sorted(set(guard.found)))


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point LOCALAPPDATA at a temp folder and clear MAGNET_* variables for every test.

    Guarantees no test reads or writes the real %LOCALAPPDATA%\\Magnet.
    """
    local = tmp_path / "localappdata"
    local.mkdir()
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))  # the Startup folder is there
    for key in list(os.environ):
        if key.startswith("MAGNET_"):
            monkeypatch.delenv(key)
    return local


@pytest.fixture(autouse=True)
def _all_log_calls_run() -> Iterator[None]:
    """Enable every log level in every test, so each log call really builds a record.

    Found in M1.15: a log call with a reserved field name crashed only when an
    earlier test had happened to leave logging at INFO. ``setLevel`` (not a plain
    attribute write) so the logging module's enabled-level cache is cleared.
    """
    import logging

    logger = logging.getLogger("magnet")
    old = logger.level
    logger.setLevel(logging.DEBUG)
    yield
    logger.setLevel(old)


@pytest.fixture(scope="session")
def _migrated_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """One database migrated to head, built once per test session."""
    from magnet.database import migrate

    db = tmp_path_factory.mktemp("template") / "magnet.db"
    migrate.upgrade(db)
    # Fold the WAL into the main file so a plain copy is complete.
    con = sqlite3.connect(db)
    try:
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        con.close()
    return db


@pytest.fixture
def migrated_db(tmp_path: Path, _migrated_template: Path) -> Path:
    """A fresh copy of a database already migrated to head (much faster than migrating)."""
    db = tmp_path / "db" / "magnet.db"
    db.parent.mkdir()
    shutil.copyfile(_migrated_template, db)
    return db


@pytest.fixture
def engine(migrated_db: Path) -> Iterator[Engine]:
    """Engine on a fresh migrated database."""
    from magnet.database.engine import create_db_engine

    eng = create_db_engine(migrated_db)
    yield eng
    eng.dispose()


# ------------------------------------------------------------------ for the web pages


@pytest.fixture
def s(engine: Engine) -> Iterator[Session]:
    with Session(engine) as session:
        yield session


@pytest.fixture
def d(s: Session) -> Demo:
    """Invented files and projects, in the session ``s``."""
    return Demo(s, NOW)


@pytest.fixture
def web(engine: Engine, migrated_db: Path) -> Iterator[Browser]:
    """A signed-in browser on the same database (commit ``s`` first)."""
    from magnet.core.clock import FakeClock
    from magnet.core.config import load_settings

    browser = Browser(engine, load_settings(data_dir=migrated_db.parent), FakeClock(NOW)).sign_in()
    yield browser
    browser.close()
