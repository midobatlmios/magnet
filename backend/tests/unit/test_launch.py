"""Failed background starts are logged and retried; SQLAlchemy runs without its .pyd files."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from magnet import cli, launch


@pytest.fixture
def background(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[int]]:
    """As under pythonw at login, without real sleeping or new processes."""
    calls: dict[str, list[int]] = {"slept": [], "respawned": []}
    monkeypatch.setattr(sys, "argv", ["magnet", "run"])
    monkeypatch.setenv(launch.ATTEMPT_ENV, "1")  # pytest puts its own stdout back
    monkeypatch.setattr(launch.time, "sleep", calls["slept"].append)
    monkeypatch.setattr(launch, "_respawn", calls["respawned"].append)
    return calls


def log_lines() -> list[dict[str, object]]:
    path = launch.startup_log_path()
    return [json.loads(x) for x in path.read_text("utf-8").splitlines()] if path.exists() else []


def test_blocked_import_is_logged_and_retried(
    background: dict[str, list[int]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(sys.modules, "magnet.cli", None)  # import raises ImportError
    assert launch.main() == 1
    assert background == {"slept": [10], "respawned": [2]}
    (line,) = log_lines()
    assert "magnet.cli" in str(line["error"]) and "Traceback" in str(line["detail"])

    monkeypatch.setenv(launch.ATTEMPT_ENV, "50")  # never gives up, delay stays capped
    launch.main()
    assert background == {"slept": [10, 600], "respawned": [2, 51]}


@pytest.mark.parametrize(("code", "retried"), [(0, False), (4, False), (1, True)])
def test_exit_codes(
    background: dict[str, list[int]], monkeypatch: pytest.MonkeyPatch, code: int, retried: bool
) -> None:
    """A clean stop or an engine already running must not start another one."""
    monkeypatch.setattr(cli, "main", lambda **_: code)
    assert launch.main() == code
    assert bool(background["respawned"]) is retried and bool(log_lines()) is retried


def test_console_run_is_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["magnet", "run"])
    monkeypatch.setattr(cli, "main", lambda: 1)
    assert launch.main() == 1 and not log_lines()


def test_log_path_matches_settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from magnet.core.config import load_settings

    assert launch.startup_log_path().parent == load_settings().log_dir
    monkeypatch.setenv("MAGNET_DATA_DIR", str(tmp_path))
    assert launch.startup_log_path().parent == load_settings().log_dir


def test_no_compiled_sqlalchemy_module_is_loaded() -> None:
    code = (
        "import sys, magnet.cli, magnet.engine.engine, sqlalchemy.util as u;"
        "bad = [n for n, m in sys.modules.items() if n.startswith('sqlalchemy')"
        " and str(getattr(m, '__file__', '')).endswith('.pyd')];"
        "assert not bad, bad; assert not u.has_compiled_ext()"
    )
    subprocess.run([sys.executable, "-c", code], check=True)
