"""Start Magnet when the user signs in: a shortcut in Windows' Startup folder (spec §6, D60).

The folder is per user, so no administrator is needed, and the user finds the entry where
Windows lists such programs (Settings, Apps, Startup). It can be turned off there too;
Magnet then says so and leaves that choice alone.
"""

from __future__ import annotations

import ctypes
import os
import sys
from ctypes import wintypes
from enum import StrEnum
from pathlib import Path
from typing import Any
from uuid import UUID

from magnet.core.errors import MagnetError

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


def turn_on() -> Autostart:
    program = Path(sys.executable).with_name("pythonw.exe")
    if not program.is_file():
        raise MagnetError(f"{program} is missing, and without it Magnet needs an open window")
    folder = startup_folder()
    try:
        folder.mkdir(parents=True, exist_ok=True)
        _write_shortcut(folder / SHORTCUT, program, "-m magnet run", Path(sys.prefix).parent)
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


# ------------------------------------------------------------------ Windows' own shortcut maker

_SHELL_LINK = "00021401-0000-0000-c000-000000000046"
_I_SHELL_LINK = "000214f9-0000-0000-c000-000000000046"
_I_PERSIST_FILE = "0000010b-0000-0000-c000-000000000046"
# Places in the lists of functions of IUnknown, IShellLinkW and IPersistFile
_QUERY, _RELEASE = 0, 2
_SET_DESCRIPTION, _SET_FOLDER, _SET_ARGUMENTS, _SET_PATH = 7, 9, 11, 20
_SAVE = 6


def _write_shortcut(link: Path, program: Path, arguments: str, folder: Path) -> None:
    if sys.platform != "win32":  # pragma: no cover
        raise MagnetError("only on Windows")
    ole32 = ctypes.WinDLL("ole32")
    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    started = ole32.CoInitializeEx(None, 2) >= 0  # 2: a thread with a window
    maker, file = ctypes.c_void_p(), ctypes.c_void_p()
    try:
        in_this_process = 1
        create = ole32.CoCreateInstance
        create.argtypes = [ctypes.c_char_p, ctypes.c_void_p, wintypes.DWORD, ctypes.c_char_p,
                           ctypes.c_void_p]  # fmt: skip
        create.restype = ctypes.HRESULT  # raises OSError
        create(_guid(_SHELL_LINK), None, in_this_process, _guid(_I_SHELL_LINK), ctypes.byref(maker))
        for function, text in (
            (_SET_PATH, str(program)),
            (_SET_ARGUMENTS, arguments),
            (_SET_FOLDER, str(folder)),
            (_SET_DESCRIPTION, "Starts Magnet when you sign in"),
        ):
            _call(maker, function, ctypes.c_wchar_p(text))
        _call(maker, _QUERY, ctypes.c_char_p(_guid(_I_PERSIST_FILE)), ctypes.byref(file))
        _call(file, _SAVE, ctypes.c_wchar_p(str(link)), wintypes.BOOL(True))
    finally:
        for thing in (file, maker):
            if thing:
                _call(thing, _RELEASE, result=ctypes.c_ulong)
        if started:
            ole32.CoUninitialize()


def _guid(text: str) -> bytes:
    return UUID(text).bytes_le


def _call(thing: ctypes.c_void_p, function: int, *args: Any, result: Any = None) -> None:
    table = ctypes.cast(thing, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    kind = ctypes.WINFUNCTYPE(result or ctypes.HRESULT, ctypes.c_void_p, *(_kind(a) for a in args))
    kind(table[function])(thing, *args)


def _kind(arg: Any) -> Any:
    known = (ctypes.c_wchar_p, ctypes.c_char_p, wintypes.BOOL)
    return type(arg) if isinstance(arg, known) else ctypes.c_void_p
