from __future__ import annotations

import io
import subprocess
import sys
from pathlib import Path

import pytest

from magnet.cli import main, package_version
from magnet.database.migrate import head_revision

HEAD = head_revision()


def run(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = main(list(argv), out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def test_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out.strip() == f"magnet {package_version()}"
    assert package_version() == "0.0.1"


def test_no_command_prints_help() -> None:
    code, out, _ = run()
    assert code == 0
    assert "usage: magnet" in out


def test_db_without_action_is_usage_error() -> None:
    code, _, err = run("db")
    assert code == 2
    assert "upgrade" in err


def test_db_upgrade_creates_and_reports(isolated_env: Path) -> None:
    db = isolated_env / "Magnet" / "magnet.db"
    code, out, _ = run("db", "upgrade")
    assert code == 0
    assert f"empty -> {HEAD}" in out
    assert db.is_file()

    code, out, _ = run("db", "upgrade")
    assert code == 0
    assert f"already at revision {HEAD}" in out


def test_db_current(isolated_env: Path) -> None:
    code, out, _ = run("db", "current")
    assert code == 0
    assert "No database yet" in out
    assert not (isolated_env / "Magnet" / "magnet.db").exists()  # current never creates it

    run("db", "upgrade")
    code, out, _ = run("db", "current")
    assert f"Revision {HEAD} (up to date)" in out


def test_config_option(tmp_path: Path) -> None:
    data = tmp_path / "elsewhere"
    cfg = tmp_path / "s.toml"
    cfg.write_text(f"data_dir = '{data.as_posix()}'\n", encoding="utf-8")
    code, out, _ = run("--config", str(cfg), "db", "upgrade")
    assert code == 0
    assert (data / "magnet.db").is_file()
    assert str(data) in out


def test_bad_config_is_clean_error(tmp_path: Path) -> None:
    cfg = tmp_path / "bad.toml"
    cfg.write_text("web_port = 1\n", encoding="utf-8")
    code, out, err = run("--config", str(cfg), "db", "upgrade")
    assert code == 1
    assert err.startswith("error: invalid settings")
    assert "Traceback" not in err
    assert out == ""


def test_python_dash_m_entry_point(isolated_env: Path) -> None:
    """The real `python -m magnet` path, as used on this machine."""
    result = subprocess.run(
        [sys.executable, "-m", "magnet", "db", "upgrade"],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert HEAD in result.stdout
    assert (isolated_env / "Magnet" / "magnet.db").is_file()
