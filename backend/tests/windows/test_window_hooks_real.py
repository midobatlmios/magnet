"""M1.5 on the real Windows API. Marked ``windows``; nothing appears on screen.

Real events come from a helper process that owns a *hidden* Tk window and
renames it. Hooks skip Magnet's own process, which is why a helper is needed.
"""

from __future__ import annotations

import os
import sys
import textwrap
import threading
import time
from pathlib import PureWindowsPath

import pytest

from magnet.collectors.window_collector import (
    CHILDID_SELF,
    EVENT_OBJECT_NAMECHANGE,
    OBJID_WINDOW,
    WinEventHookThread,
)

if sys.platform == "win32":
    from magnet.collectors.win32 import Win32WindowApi

pytestmark = pytest.mark.windows

RENAMER = textwrap.dedent(
    """
    import os, sys, time, tkinter
    root = tkinter.Tk()
    root.withdraw()                      # never shown on screen
    root.update()
    print(os.getpid(), root.wm_frame(), flush=True)
    for i in range(40):
        root.title(f"magnet-hook-test {i}")
        root.update()
        time.sleep(0.05)
    root.destroy()
    """
)


def test_api_describes_this_process() -> None:
    api = Win32WindowApi()
    exe = api.process_image(os.getpid())
    assert exe is not None
    assert PureWindowsPath(exe).name.lower().startswith("python")


def test_api_handles_nonsense_inputs() -> None:
    api = Win32WindowApi()
    assert api.window_title(0) is None
    assert api.window_pid(0) is None
    assert api.process_image(0) is None  # the idle "process" is not openable
    assert isinstance(api.foreground_window(), int)


def test_api_foreground_window_is_describable() -> None:
    api = Win32WindowApi()
    hwnd = api.foreground_window()
    if hwnd == 0:
        pytest.skip("no foreground window (locked or service session)")
    assert api.window_pid(hwnd) is not None


def test_hooks_install_receive_events_and_stop() -> None:
    import subprocess

    seen: list[tuple[int, int, int, int]] = []
    lock = threading.Lock()

    def handler(event: int, hwnd: int, id_object: int, id_child: int) -> None:
        with lock:
            seen.append((event, hwnd, id_object, id_child))

    hooks = WinEventHookThread(handler).start()
    try:
        proc = subprocess.Popen([sys.executable, "-c", RENAMER], stdout=subprocess.PIPE, text=True)
        assert proc.stdout is not None
        _pid, frame = proc.stdout.readline().split()
        helper_hwnd = int(frame, 16)
        proc.wait(30)
        proc.stdout.close()
        time.sleep(0.3)  # let the last out-of-context events arrive
    finally:
        hooks.stop()
    assert not hooks.is_alive

    api = Win32WindowApi()
    with lock:
        renames = [
            s
            for s in seen
            if s[0] == EVENT_OBJECT_NAMECHANGE
            and s[1] == helper_hwnd
            and s[2] == OBJID_WINDOW
            and s[3] == CHILDID_SELF
        ]
    assert len(renames) >= 10, f"only {len(renames)} rename events from the helper window"
    assert api.window_title(helper_hwnd) is None  # window is gone now


def test_stop_is_idempotent_and_safe_before_start() -> None:
    WinEventHookThread(lambda *_: None).stop()  # never started: no error
    hooks = WinEventHookThread(lambda *_: None).start()
    hooks.stop()
    hooks.stop()


# ------------------------------------------------------------------ M1.7 input state


def test_real_idle_time_and_lock_state() -> None:
    from magnet.collectors.win32 import Win32InputApi

    api = Win32InputApi()
    idle = api.idle_ms()
    assert 0 <= idle < 2**32
    assert isinstance(api.is_locked(), bool)


# ------------------------------------------------------------------ M1.8 known folders


def test_real_known_folders_resolve() -> None:
    from pathlib import Path

    from magnet.collectors.known_folders import resolve_watched_folders, watch_roots
    from magnet.collectors.win32 import Win32FolderApi

    folders = {f.name: f for f in resolve_watched_folders(Win32FolderApi())}
    assert set(folders) == {"desktop", "downloads", "pictures", "screenshots"}
    for f in folders.values():
        assert f.path.is_absolute()
    assert folders["desktop"].exists and folders["downloads"].exists
    # Windows' own view of the Desktop must match the shell's.
    assert folders["desktop"].path == Path(os.path.expandvars(r"%USERPROFILE%")) / "Desktop" or (
        "OneDrive" in str(folders["desktop"].path)
    )
    roots = watch_roots(folders.values())
    assert len(roots) >= 2


def test_real_unknown_folder_id_is_none() -> None:
    from magnet.collectors.win32 import Win32FolderApi

    assert Win32FolderApi().known_folder_path("00000000-0000-0000-0000-000000000001") is None
