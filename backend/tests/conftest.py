"""Shared test fixtures."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest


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
