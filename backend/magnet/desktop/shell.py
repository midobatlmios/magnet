"""Opens files and folders the way a double-click does (spec §8.1 "O", §10).

A program or script is never started: one wrong key in the inbox would run a downloaded
installer. Its folder is shown instead, with the file selected.
"""

from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path, PureWindowsPath

from magnet.core.errors import MagnetError
from magnet.desktop import autostart

# What Windows would run, or what changes Windows when opened.
_PROGRAMS = (
    ".appinstaller .appx .appxbundle .application .bat .chm .cmd .com .cpl .exe .gadget "
    ".hta .inf .ins .isp .iso .jar .js .jse .library-ms .lnk .msc .msi .msix .msixbundle "
    ".msp .mst .pif .ps1 .ps1xml .psc1 .psm1 .py .pyc .pyw .pyz .reg .scf .scr .sct "
    ".search-ms .settingcontent-ms .shb .sys .url .vb .vbe .vbs .vhd .vhdx .website .ws "
    ".wsc .wsf .wsh .xbap .xll"
)
PROGRAMS = frozenset(_PROGRAMS.split())


def is_program(path: str) -> bool:
    # Windows ignores dots and spaces at the end of a name.
    return PureWindowsPath(path.rstrip(". ")).suffix.casefold() in PROGRAMS


class WindowsShell:
    def open_file(self, path: str) -> None:
        if not Path(path).is_file():
            raise MagnetError("this file is not there any more")
        if is_program(path):
            self.show_in_folder(path)
        else:
            _start(path)

    def show_in_folder(self, path: str) -> None:
        if not Path(path).exists():
            self.open_folder(str(Path(path).parent))
        else:
            _select(path)

    def open_folder(self, path: str) -> None:
        """The folder, or the nearest one above it that still exists."""
        for folder in (Path(path), *Path(path).parents):
            if folder.is_dir():
                return _start(str(folder))
        raise MagnetError("its folder is not there any more")

    def autostart(self) -> str:
        return autostart.state()

    def set_autostart(self, on: bool) -> str:
        return autostart.turn_on() if on else autostart.turn_off()


def _start(path: str) -> None:
    if sys.platform != "win32":  # pragma: no cover
        raise MagnetError("only on Windows")
    try:
        os.startfile(path)  # noqa: S606 - a document or a folder from our own database
    except OSError as exc:
        raise MagnetError(f"Windows could not open it ({exc.strerror})") from exc


def _select(path: str) -> None:
    if sys.platform != "win32":  # pragma: no cover
        raise MagnetError("only on Windows")
    # Not "explorer /select,PATH": Explorer reads a comma in a name as a separator.
    shell32, ole32 = ctypes.WinDLL("shell32"), ctypes.WinDLL("ole32")
    shell32.ILCreateFromPathW.restype = ctypes.c_void_p
    shell32.ILCreateFromPathW.argtypes = [ctypes.c_wchar_p]
    shell32.ILFree.argtypes = [ctypes.c_void_p]
    shell32.SHOpenFolderAndSelectItems.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.c_void_p,
        ctypes.c_ulong,
    ]
    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    started = ole32.CoInitializeEx(None, 2) >= 0  # 2: a thread with a window
    try:
        item = shell32.ILCreateFromPathW(path)
        if not item:
            raise MagnetError("Windows could not find it")
        try:
            result = shell32.SHOpenFolderAndSelectItems(item, 0, None, 0)
        finally:
            shell32.ILFree(item)
        if result != 0:
            raise MagnetError("Windows could not show it")
    finally:
        if started:
            ole32.CoUninitialize()
