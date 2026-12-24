"""Windows' own shortcut maker: ``IShellLinkW``, called without another package."""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes
from pathlib import Path
from typing import Any
from uuid import UUID

from magnet.core.errors import MagnetError

_SHELL_LINK = "00021401-0000-0000-c000-000000000046"
_I_SHELL_LINK = "000214f9-0000-0000-c000-000000000046"
_I_PERSIST_FILE = "0000010b-0000-0000-c000-000000000046"
# Places in the lists of functions of IUnknown, IShellLinkW and IPersistFile
_QUERY, _RELEASE = 0, 2
_SET_DESCRIPTION, _SET_FOLDER, _SET_ARGUMENTS, _SET_ICON, _SET_PATH = 7, 9, 11, 17, 20
_SAVE = 6


def write_shortcut(
    link: Path,
    program: Path,
    arguments: str,
    folder: Path,
    description: str,
    icon: Path | None = None,
) -> None:
    """``folder``: where the program starts. Raises ``OSError``."""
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
            (_SET_DESCRIPTION, description),
        ):
            _call(maker, function, ctypes.c_wchar_p(text))
        if icon is not None:
            _call(maker, _SET_ICON, ctypes.c_wchar_p(str(icon)), ctypes.c_int(0))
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
    known = (ctypes.c_wchar_p, ctypes.c_char_p, ctypes.c_int, wintypes.BOOL)
    return type(arg) if isinstance(arg, known) else ctypes.c_void_p
