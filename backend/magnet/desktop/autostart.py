"""Start Magnet when the user signs in: a shortcut in Windows' Startup folder (spec §6, D60).

The folder is per user, so no administrator is needed, and the user finds the entry where
Windows lists such programs (Settings, Apps, Startup). It can be turned off there too;
Magnet then says so and leaves that choice alone.
"""

from __future__ import annotations

import os
import sys
from enum import StrEnum
from pathlib import Path

from magnet.core.errors import MagnetError
from magnet.desktop.shortcut import write_shortcut

SHORTCUT = "Magnet engine.lnk"
_CHOICES = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\StartupFolder"


class Autostart(StrEnum):
    ON = "on"
    OFF = "off"
    BLOCKED = "blocked"  # the user turned it off in Windows


def startup_folder() -> Path:
    roaming = os.environ.get("APPDATA")
    if not roaming:
        raise MagnetError("Windows does not say where its Startup folder is")
    return Path(roaming, "Microsoft", "Windows", "Start Menu", "Programs", "Startup")


def state() -> Autostart:
    if not (startup_folder() / SHORTCUT).is_file():
        return Autostart.OFF
    return Autostart.BLOCKED if _turned_off_in_windows() else Autostart.ON


def turn_on(program: Path | None = None) -> Autostart:
    program = program or Path(sys.executable).with_name("pythonw.exe")
    if not program.is_file():
        raise MagnetError(f"{program} is missing, and without it Magnet needs an open window")
    folder = startup_folder()
    try:
        folder.mkdir(parents=True, exist_ok=True)
        # Not the program's own folder: a browser that Magnet opens would keep it in use.
        write_shortcut(
            folder / SHORTCUT,
            program,
            "-m magnet run",
            Path.home(),
            "Starts Magnet when you sign in",
        )
    except OSError as exc:
        raise MagnetError(f"Windows did not make the shortcut ({exc.strerror or exc})") from exc
    return state()


def turn_off() -> Autostart:
    try:
        (startup_folder() / SHORTCUT).unlink(missing_ok=True)
    except OSError as exc:
        raise MagnetError(f"the shortcut could not be deleted ({exc.strerror})") from exc
    return Autostart.OFF


def _turned_off_in_windows() -> bool:
    """Windows keeps the switch of its own list here. An odd first byte means off."""
    if sys.platform != "win32":  # pragma: no cover
        return False
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _CHOICES) as key:
            value, _ = winreg.QueryValueEx(key, SHORTCUT)
    except OSError:  # never touched there
        return False
    return isinstance(value, bytes) and bool(value) and value[0] % 2 == 1
