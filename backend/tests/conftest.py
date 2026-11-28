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


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Skip ``@pytest.mark.windows`` tests when not running on Windows."""
    if sys.platform == "win32":
        return
    skip = pytest.mark.skip(reason="needs Windows")
    for item in items:
        if "windows" in item.keywords:
            item.add_marker(skip)


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point LOCALAPPDATA at a temp folder and clear MAGNET_* variables for every test.

    Guarantees no test reads or writes the real %LOCALAPPDATA%\\Magnet.
    """
    local = tmp_path / "localappdata"
    local.mkdir()
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    for key in list(os.environ):
        if key.startswith("MAGNET_"):
            monkeypatch.delenv(key)
    return local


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
