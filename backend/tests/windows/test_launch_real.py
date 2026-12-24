"""M6.6 with real processes: the whole background Magnet, on a folder and data of its own.

An icon appears next to the clock for some seconds."""

from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import time
from collections.abc import Callable
from ctypes import wintypes
from pathlib import Path
from typing import Any

import pytest

from magnet import launch

pytestmark = pytest.mark.windows

if sys.platform != "win32":
    pytest.skip("needs Windows", allow_module_level=True)

_SYNCHRONIZE, _TERMINATE, _WAITING = 0x100000, 0x1, 258
_QUERYENDSESSION, _ENDSESSION = 0x11, 0x16
_EACH = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
kernel32, user32 = ctypes.WinDLL("kernel32"), ctypes.WinDLL("user32")
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
user32.SendMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)


class Program:
    """A process that this test started. The handle makes sure that it stays that one."""

    def __init__(self, pid: int) -> None:
        self.pid = pid
        self._handle = kernel32.OpenProcess(_SYNCHRONIZE | _TERMINATE, False, pid)
        assert self._handle

    def runs(self, wait_s: float = 0) -> bool:
        return bool(kernel32.WaitForSingleObject(self._handle, int(wait_s * 1000)) == _WAITING)

    def end(self, code: int = 1) -> None:
        kernel32.TerminateProcess(self._handle, code)

    def close(self) -> None:
        self.end()
        kernel32.CloseHandle(self._handle)

    def windows(self) -> list[int]:
        found: list[int] = []

        def add(window: int, _: int) -> bool:
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(wintypes.HWND(window), ctypes.byref(pid))
            if pid.value == self.pid:
                found.append(window)
            return True

        user32.EnumWindows(_EACH(add), 0)
        return found


def wait_for[T](check: Callable[[], T], seconds: float = 60) -> T:
    end = time.monotonic() + seconds
    while not (found := check()) and time.monotonic() < end:
        time.sleep(0.1)
    assert found
    return found


def test_crash_restart_and_shutdown(tmp_path: Path, isolated_env: Path) -> None:
    data, watched = isolated_env / "Magnet", tmp_path / "watched"
    watched.mkdir()
    config = tmp_path / "settings.toml"
    config.write_text(
        f"watched_known_folders = []\nextra_watched_folders = ['{watched}']\nweb_port = 18765\n",
        encoding="utf-8",
    )
    programs: list[Program] = []

    def status() -> dict[str, Any]:
        try:
            found = json.loads((data / "status.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return found if isinstance(found, dict) else {}

    def engine(after: int = 0) -> Program:
        """Once it runs, with its icon."""

        def pid() -> int:
            now = status()
            ready = (now.get("components") or {}).get("tray") and not now.get("stopped")
            return int(now["pid"]) if ready and now["pid"] != after else 0

        programs.append(Program(wait_for(pid)))
        return programs[-1]

    # As the startup entry does it: the venv's starter, the launcher behind it, the engine.
    pythonw = str(Path(sys.executable).with_name("pythonw.exe"))
    starter = subprocess.Popen(
        [pythonw, "-m", "magnet", "--config", str(config), "run"], cwd=Path(sys.prefix).parent
    )
    try:
        first = engine()
        assert starter.poll() is None and first.pid != starter.pid

        first.end(0xC0000005)  # what Windows does with a program that breaks down
        second = engine(after=first.pid)
        lines = launch.read_startup_log(data / "logs" / launch.STARTUP_LOG)
        assert [x["msg"] for x in lines] == [launch.CRASHED, launch.AGAIN]
        assert lines[0]["code"] == "0xC0000005"

        starter.terminate()  # shutdown: first the programs without a window, without asking
        starter.wait(10)
        assert second.runs(wait_s=1)
        for message, really in ((_QUERYENDSESSION, 0), (_ENDSESSION, 1)):  # then the others
            for window in second.windows():
                user32.SendMessageW(window, message, really, 0)
        assert not second.runs(wait_s=10)
        assert status()["stopped"] and status()["clean_stop"]
        assert len(launch.read_startup_log(data / "logs" / launch.STARTUP_LOG)) == 2
    finally:
        starter.kill()
        for program in programs:
            program.close()


def test_a_damaged_database_is_said(isolated_env: Path) -> None:
    """The engine cannot start. The launcher reads the reason in the log."""
    data = isolated_env / "Magnet"
    data.mkdir()
    (data / "magnet.db").write_bytes(b"no database" * 1000)
    done = subprocess.run(
        [sys.executable, "-m", "magnet", "run"],
        env={**os.environ, launch.ENGINE_ENV: "1"},
        cwd=Path(sys.prefix).parent,
        timeout=60,
        check=False,
    )
    assert done.returncode == launch.EXIT_START_FAILED
    (line,) = launch.read_startup_log(data / "logs" / launch.STARTUP_LOG)
    assert launch.is_damage(line["error"])


def test_the_message_is_a_window_with_the_text() -> None:
    """Shown for a moment, and closed again by this test."""
    launch._tell("Magnet cannot start, so nothing is recorded.\n\n(a test; it closes by itself)")
    me = Program.__new__(Program)
    me.pid = os.getpid()

    def text(window: int) -> str:
        found = ctypes.create_unicode_buffer(200)
        user32.GetWindowTextW(wintypes.HWND(window), found, 200)
        return found.value

    def box() -> int:
        return next((w for w in me.windows() if text(w) == "Magnet" and _is_box(w)), 0)

    window = wait_for(box, 10)
    try:
        texts: list[str] = []

        def add(part: int, _: int) -> bool:
            texts.append(text(part))
            return True

        user32.EnumChildWindows(wintypes.HWND(window), _EACH(add), 0)
        assert any("nothing is recorded" in t for t in texts)
    finally:
        user32.PostMessageW(wintypes.HWND(window), 0x10, 0, 0)  # close
    end = time.monotonic() + 10
    while box() and time.monotonic() < end:
        time.sleep(0.05)
    assert not box()


def _is_box(window: int) -> bool:
    name = ctypes.create_unicode_buffer(50)
    user32.GetClassNameW(wintypes.HWND(window), name, 50)
    return name.value == "#32770"
