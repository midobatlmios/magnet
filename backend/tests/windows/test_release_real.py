"""M6.8 with the real thing: build a release, install it, run it, update it, remove it.

On this PC with Smart App Control on, this also shows that Windows lets it start. Folders,
data and registry keys are the test's own. An icon appears next to the clock for some
seconds."""

from __future__ import annotations

import contextlib
import ctypes
import json
import os
import subprocess
import sys
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

pytestmark = [pytest.mark.windows, pytest.mark.slow]
if sys.platform != "win32":
    pytest.skip("needs Windows", allow_module_level=True)

import winreg  # noqa: E402

from magnet import install, launch  # noqa: E402
from magnet.desktop import autostart  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]


def wait_for[T](check: Callable[[], T], seconds: float = 60) -> T:
    end = time.monotonic() + seconds
    while not (found := check()) and time.monotonic() < end:
        time.sleep(0.1)
    assert found
    return found


def test_from_the_build_to_the_removal(tmp_path: Path, isolated_env: Path) -> None:
    built = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "build_release.py"), "--to", str(tmp_path)],
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert built.returncode == 0, built.stdout + built.stderr
    (source,) = tmp_path.glob("Magnet-*")

    data, watched = isolated_env / "Magnet", tmp_path / "watched"
    watched.mkdir()
    (watched / "a file.txt").write_text("x")
    data.mkdir()
    (data / "settings.toml").write_text(
        f"watched_known_folders = []\nextra_watched_folders = ['{watched}']\nweb_port = 18766\n",
        encoding="utf-8",
    )
    key = rf"Software\Magnet tests\{uuid.uuid4().hex}"
    menu = autostart.startup_folder().parent
    to = install.Places(isolated_env / "Programs" / "Magnet", menu, rf"{key}\Magnet", rf"{key}\Env")

    started: list[subprocess.Popen[bytes]] = []

    def status() -> dict[str, Any]:
        try:
            found = json.loads((data / "status.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return found if isinstance(found, dict) else {}

    def start(places: install.Places) -> None:
        """As the startup entry does it, but with the folders of this test."""
        before = status().get("pid")
        started.append(
            subprocess.Popen([str(places.pythonw), "-m", "magnet", "run"], cwd=Path.home())
        )

        def runs() -> bool:
            now = status()
            ready = (now.get("components") or {}).get("tray") and not now.get("stopped")
            return bool(ready) and now["pid"] != before

        wait_for(runs, 90)

    def magnet(*words: str) -> subprocess.CompletedProcess[str]:
        """The command that the user types."""
        return subprocess.run(
            [os.environ["COMSPEC"], "/d", "/c", str(to.commands / "magnet.cmd"), *words],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
            stdin=subprocess.DEVNULL,
        )

    def double_click(*words: str) -> subprocess.CompletedProcess[str]:
        """What a double click does, but never without words: that would install for real."""
        assert words
        return subprocess.run(
            [os.environ["COMSPEC"], "/d", "/c", str(source / "Install Magnet.cmd"), *words],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
            stdin=subprocess.DEVNULL,
        )

    assert double_click("--check").returncode == 0
    (source / "python").rename(source / "not unpacked")
    assert "unpack the whole folder" in double_click("--check").stdout
    (source / "not unpacked").rename(source / "python")

    assert not ctypes.windll.shell32.IsUserAnAdmin()  # none of this needs more
    try:
        install.install(source, to, start=start)
        first = status()["pid"]
        shown = magnet("status")
        assert shown.returncode == 0, shown.stdout + shown.stderr
        assert f"running (pid {first}" in shown.stdout
        assert "magnet 0" in magnet("--version").stdout
        link = magnet("open", "--no-browser").stdout
        assert "http://127.0.0.1:18766/" in link
        assert wait_for(lambda: "a file.txt" in magnet("search", "file").stdout)
        assert f"Folder: {data / 'snapshots'}" in magnet("eval", "snapshot").stdout

        install.install(source, to, start=start)  # an update, with Magnet running
        assert status()["pid"] != first and status()["clean_stop"] is not None
        assert sorted(p.name for p in to.program.parent.iterdir()) == ["Magnet"]
        assert not launch.read_startup_log(data / "logs" / launch.STARTUP_LOG)  # no crash

        # From inside, as in Settings, Apps: the Python that runs is in the folder that goes.
        last = status()["pid"]
        words = ", ".join(repr(str(x)) for x in (to.uninstall_key, to.environment_key))
        code = (
            "from pathlib import Path; from magnet.install import Places, uninstall; "
            f"uninstall(Places(Path({str(to.program)!r}), Path({str(menu)!r}), {words}))"
        )
        removed = subprocess.run(
            [str(to.python), "-c", code], capture_output=True, text=True, timeout=120, check=False
        )
        assert removed.returncode == 0, removed.stderr
        assert status()["pid"] == last and status()["stopped"]
        assert wait_for(lambda: not to.program.exists())
        assert (data / "magnet.db").exists() and (watched / "a file.txt").exists()
        assert not to.shortcut.exists()
        assert autostart.state() is autostart.Autostart.OFF
    finally:
        install.stop_running()
        for launcher in started:
            launcher.wait(30)
        for name in (rf"{key}\Magnet", rf"{key}\Env", key):
            with contextlib.suppress(FileNotFoundError):
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, name)
