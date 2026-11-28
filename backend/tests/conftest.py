"""Shared test fixtures."""

from __future__ import annotations

import os
from pathlib import Path

import pytest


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
