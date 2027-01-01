"""Install, update and remove Magnet for one user, without administrator rights (D62).

``Install Magnet.cmd`` in a release runs this with the Python inside that release. The
program goes to ``%LOCALAPPDATA%\\Programs\\Magnet``. What Magnet recorded is somewhere else
(``%LOCALAPPDATA%\\Magnet``) and is never touched here, also not when Magnet is removed.

**The old version is touched last.** The new one is copied beside it, compared with the
list of the release, and has to load everything it needs: Smart App Control can refuse a
file, and then nothing has changed yet. Only then the running Magnet is stopped and the
two folders change places.

Standard library only, like ``launch.py``.
"""

from __future__ import annotations

import contextlib
import ctypes
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from magnet.core.errors import MagnetError
from magnet.desktop import autostart
from magnet.desktop.shortcut import write_shortcut
from magnet.launch import startup_log_path

MANIFEST = "release.json"
START_MENU = "Magnet.lnk"
_STOP_S, _FREE_S, _START_S = 40.0, 20.0, 90.0
_NO_WINDOW = 0x08000000

Say = Callable[[str], object]


class InstallError(MagnetError):
    """The program folder is as it was before."""


@dataclass(frozen=True, slots=True)
class Places:
    """Where the parts go. All of it belongs to the user who installs."""

    program: Path
    start_menu: Path
    uninstall_key: str = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\Magnet"
    environment_key: str = "Environment"

    @property
    def python(self) -> Path:
        return self.program / "python" / "python.exe"

    @property
    def pythonw(self) -> Path:
        return self.program / "python" / "pythonw.exe"

    @property
    def commands(self) -> Path:
        return self.program / "bin"

    @property
    def shortcut(self) -> Path:
        return self.start_menu / START_MENU


def places() -> Places:
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        raise InstallError("Windows does not say where programs of this user go")
    return Places(Path(local, "Programs", "Magnet"), autostart.startup_folder().parent)


def data_dir() -> Path:
    return startup_log_path().parent.parent


def release_of(python: str | None = None) -> Path | None:
    """The release or the installed folder that this Python belongs to."""
    folder = Path(python or sys.executable).resolve().parent.parent
    return folder if (folder / MANIFEST).is_file() else None


def read_manifest(folder: Path) -> dict[str, Any]:
    try:
        found = json.loads((folder / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise InstallError(f"{folder / MANIFEST} cannot be read") from exc
    if not isinstance(found, dict) or not isinstance(found.get("files"), dict):
        raise InstallError(f"{folder / MANIFEST} is not the list of a release")
    return found


# ------------------------------------------------------------------ install


def install(
    source: Path,
    to: Places,
    say: Say = print,
    *,
    works: Callable[[Path], None] | None = None,
    stop: Callable[[], bool] | None = None,
    start: Callable[[Places], None] | None = None,
) -> None:
    target = to.program
    new, old = (target.with_name(target.name + end) for end in (".new", ".old"))
    if source.resolve() in (target.resolve(), new.resolve(), old.resolve()):
        raise InstallError("this Magnet is installed already; start the new release instead")
    manifest = read_manifest(source)
    if old.exists() and not target.exists():
        old.rename(target)  # the last update was cut off between its two steps
    update = target.exists()
    if update and not (target / MANIFEST).is_file() and any(target.iterdir()):
        raise InstallError(f"{target} holds something else, so nothing was changed")

    say(f"Copying Magnet {manifest['version']} ...")
    try:
        _remove(new)
        _remove(old)
        shutil.copytree(source, new)
        _compare(new, manifest)
        say("Checking that it starts on this PC ...")
        (works or loads)(new / "python" / "python.exe")
    except OSError as exc:
        _remove(new)
        raise InstallError(f"the files could not be copied ({exc.strerror or exc})") from exc
    except InstallError:
        _remove(new)
        raise

    was_running = (stop or stop_running)()
    try:
        _swap(new, target, old)
    except OSError as exc:
        _remove(new)
        if was_running and update:
            (start or start_magnet)(to)
        raise InstallError(
            f"{target} is in use, so the old version stays. Close windows that show it or "
            "run Magnet, then try again"
        ) from exc

    # Off stays off: at an update that is the user's choice.
    if not update or autostart.state() is not autostart.Autostart.OFF:
        autostart.turn_on(to.pythonw)
    to.start_menu.mkdir(parents=True, exist_ok=True)
    write_shortcut(
        to.shortcut,
        to.pythonw,
        "-m magnet open",
        Path.home(),
        "Your computer remembers what you were working on",
        icon=target / "magnet.ico",
    )
    _list_in_windows(to, manifest)
    _change_path(to, add=True)
    say("Starting Magnet ...")
    (start or start_magnet)(to)
    _remove(old)


def loads(python: Path) -> None:
    """Load everything Magnet needs, in a process of the new copy."""
    done = subprocess.run(  # noqa: S603 - the copy made just now
        [str(python), "-m", "magnet.install", "--check"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=300,
        check=False,
        cwd=Path.home(),
        creationflags=_NO_WINDOW,
    )
    if done.returncode != 0:
        lines = (done.stderr or done.stdout).strip().splitlines()
        reason = lines[-1] if lines else f"exit code {done.returncode}"
        raise InstallError(
            f"Magnet does not start on this PC, so nothing was changed. {reason}\n"
            "If Smart App Control blocked it, Windows Security shows that under App & browser "
            "control"
        )


def _check() -> int:
    import magnet.api.server
    import magnet.app
    import magnet.cli
    import magnet.desktop.icon
    import magnet.engine.engine
    import magnet.text.worker  # noqa: F401 - a process of its own needs it (M7.4)

    return 0


def _compare(folder: Path, manifest: dict[str, Any]) -> None:
    for name, digest in manifest["files"].items():
        try:
            found = hashlib.sha256((folder / name).read_bytes()).hexdigest()
        except FileNotFoundError:
            found = ""
        if found != digest:
            raise InstallError(f"the release is not complete ({name}). Unpack it again")


def _swap(new: Path, target: Path, old: Path) -> None:
    if target.exists():
        _patiently(lambda: target.rename(old))
    try:
        _patiently(lambda: new.rename(target))
    except OSError:
        if old.exists():
            old.rename(target)
        raise


def _patiently(action: Callable[[], object]) -> None:
    """The launcher ends a moment after the engine, and virus scanners look at new files."""
    end = time.monotonic() + _FREE_S
    while True:
        try:
            action()
            return
        except PermissionError:
            if time.monotonic() >= end:
                raise
            time.sleep(0.2)


def _remove(folder: Path) -> None:
    """Only ever the two folders beside the program, which are made here."""
    if folder.exists():
        shutil.rmtree(folder, ignore_errors=True)


# ------------------------------------------------------------------ the running Magnet


def _status() -> dict[str, Any]:
    try:
        found = json.loads((data_dir() / "status.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def stop_running() -> bool:
    """Stop Magnet cleanly, whichever version runs. False: it did not run."""
    now = _status()
    pid = now.get("pid")
    if not isinstance(pid, int) or now.get("stopped") or sys.platform != "win32":
        return False
    kernel32, user32 = ctypes.WinDLL("kernel32"), ctypes.WinDLL("user32")
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    user32.SendMessageTimeoutW.argtypes = [
        wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM, wintypes.UINT,
        wintypes.UINT, ctypes.c_void_p,
    ]  # fmt: skip
    may_wait, still_runs = 0x100000, 258
    process = kernel32.OpenProcess(may_wait, False, pid)
    if not process:
        return False
    try:
        if kernel32.WaitForSingleObject(process, 0) != still_runs:
            return False
        windows = _windows_of(pid)
        if not windows:
            if _is_python(pid):
                raise InstallError(
                    "Magnet runs, but without its icon next to the clock it cannot be stopped "
                    "from here. Close the window that it runs in, then try again"
                )
            return False  # another program got the number of a Magnet that is gone
        # What Windows says to a program at sign-out: Magnet then stops cleanly (D50).
        for message, really in ((0x11, 0), (0x16, 1)):
            for window in windows:
                user32.SendMessageTimeoutW(window, message, really, 0, 2, 15_000, None)
        if kernel32.WaitForSingleObject(process, int(_STOP_S * 1000)) == still_runs:
            raise InstallError("Magnet did not stop. Nothing was changed")
        return True
    finally:
        kernel32.CloseHandle(process)


def _windows_of(pid: int) -> list[int]:
    user32 = ctypes.WinDLL("user32")
    found: list[int] = []

    def add(window: int, _: int) -> bool:
        owner, name = wintypes.DWORD(), ctypes.create_unicode_buffer(100)
        user32.GetWindowThreadProcessId(wintypes.HWND(window), ctypes.byref(owner))
        user32.GetClassNameW(wintypes.HWND(window), name, 100)
        if owner.value == pid and name.value.startswith("Magnet"):
            found.append(window)
        return True

    each = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows(each(add), 0)
    return found


def _is_python(pid: int) -> bool:
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.OpenProcess.restype = wintypes.HANDLE
    process = wintypes.HANDLE(kernel32.OpenProcess(0x1000, False, pid))
    name, size = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
    kernel32.QueryFullProcessImageNameW(process, 0, name, ctypes.byref(size))
    kernel32.CloseHandle(process)
    return Path(name.value).name.lower().startswith("python")


def start_magnet(to: Places) -> None:
    """Like a click in the Start menu: Explorer starts it, so it does not depend on this
    window. It opens Magnet's page once it runs."""
    before = _status().get("pid")
    _leave_running([str(_windows_folder() / "explorer.exe"), str(to.shortcut)])
    end = time.monotonic() + _START_S
    while time.monotonic() < end:
        now = _status()
        if now.get("pid") not in (None, before) and not now.get("stopped"):
            return
        time.sleep(0.3)
    raise MagnetError(
        f"Magnet is installed, but it does not start. The reason is in {startup_log_path()}"
    )


def _windows_folder() -> Path:
    return Path(os.environ.get("SYSTEMROOT", r"C:\Windows"))


# ------------------------------------------------------------------ what Windows knows


def _list_in_windows(to: Places, manifest: dict[str, Any]) -> None:
    """The entry in Settings, Apps, Installed apps."""
    if sys.platform != "win32":  # pragma: no cover
        return
    import winreg

    size = sum(f.stat().st_size for f in to.program.rglob("*") if f.is_file()) // 1024
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, to.uninstall_key) as key:
        for name, text in {
            "DisplayName": "Magnet",
            "DisplayVersion": str(manifest["version"]),
            "Publisher": "Magnet",
            "DisplayIcon": str(to.program / "magnet.ico"),
            "InstallLocation": str(to.program),
            "UninstallString": f'"{to.pythonw}" -m magnet uninstall',
        }.items():
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ, text)
        for name, number in {"NoModify": 1, "NoRepair": 1, "EstimatedSize": size}.items():
            winreg.SetValueEx(key, name, 0, winreg.REG_DWORD, number)


def _change_path(to: Places, *, add: bool) -> None:
    """The user's own PATH, for the ``magnet`` command. Everything else in it stays as it
    is, letter by letter."""
    if sys.platform != "win32":  # pragma: no cover
        return
    import winreg

    ours = str(to.commands)
    access = winreg.KEY_READ | winreg.KEY_WRITE
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, to.environment_key, 0, access) as key:
        try:
            value, kind = winreg.QueryValueEx(key, "Path")
        except FileNotFoundError:
            value, kind = "", winreg.REG_EXPAND_SZ
        if kind not in (winreg.REG_SZ, winreg.REG_EXPAND_SZ):
            return
        changed = with_folder(value, ours) if add else without_folder(value, ours)
        if changed == value:
            return
        winreg.SetValueEx(key, "Path", 0, kind, changed)
    everyone, settings_changed = wintypes.HWND(0xFFFF), 0x1A
    ctypes.WinDLL("user32").SendMessageTimeoutW(
        everyone, settings_changed, 0, ctypes.c_wchar_p("Environment"), 2, 1_000, None
    )


def with_folder(path: str, folder: str) -> str:
    if any(_same(part, folder) for part in path.split(";")):
        return path
    return f"{path}{'' if not path or path.endswith(';') else ';'}{folder}"


def without_folder(path: str, folder: str) -> str:
    return ";".join(part for part in path.split(";") if not _same(part, folder))


def _same(part: str, folder: str) -> bool:
    return part.strip().rstrip("\\").casefold() == folder.rstrip("\\").casefold()


# ------------------------------------------------------------------ remove


def uninstall(to: Places, say: Say = print, *, stop: Callable[[], bool] | None = None) -> None:
    """Everything that ``install`` made. Not what Magnet recorded."""
    if not (to.program / MANIFEST).is_file():
        raise InstallError("this Magnet was not installed, so there is nothing to remove")
    (stop or stop_running)()
    autostart.turn_off()
    to.shortcut.unlink(missing_ok=True)
    _change_path(to, add=False)
    if sys.platform == "win32":
        import winreg

        with contextlib.suppress(FileNotFoundError):
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, to.uninstall_key)
    _delete_when_this_ends(to.program)
    say(f"Magnet is removed. What it recorded is still there: {data_dir()}")
    say("If you do not want to keep that, delete this folder yourself.")


def _delete_when_this_ends(folder: Path) -> None:
    """Python runs from this folder, so Windows' own command line deletes it, for as long as
    it takes this process to end. The name goes through the environment: no quoting."""
    work = (
        'for /l %i in (1,1,30) do @if exist "%MAGNET_FOLDER%" '
        '(rd /s /q "%MAGNET_FOLDER%" 2>nul & ping -n 2 127.0.0.1 >nul)'
    )
    command = _windows_folder() / "System32" / "cmd.exe"
    _leave_running(
        f'"{command}" /d /c "{work}"',  # as text: cmd has its own rules for quotes
        env={**os.environ, "MAGNET_FOLDER": str(folder)},
        cwd=_windows_folder(),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=_NO_WINDOW,
    )


_left: list[subprocess.Popen[bytes]] = []


def _leave_running(command: str | list[str], **how: Any) -> None:
    """For programs that go on when this one ends. Kept, or Python warns about them."""
    _left.append(subprocess.Popen(command, **how))  # noqa: S603 - fixed commands


# ------------------------------------------------------------------ Install Magnet.cmd


def main() -> int:
    if "--check" in sys.argv[1:]:
        return _check()
    source = release_of()
    try:
        if source is None:
            raise InstallError("start this with Install Magnet.cmd from a release")
        to = places()
        install(source, to)
    except MagnetError as exc:
        print(f"\nThat did not work: {exc}.")
        return 1
    print("\nMagnet is installed and runs. Its icon is next to the clock.")
    print("In a new terminal window you can also use the command: magnet status")
    return 0


if __name__ == "__main__":
    sys.exit(main())
