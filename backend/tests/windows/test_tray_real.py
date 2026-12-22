"""M5.8 with the real Windows tray. An icon appears for a moment; no menu opens."""

from __future__ import annotations

import ctypes
import sys
import time
from collections.abc import Callable
from ctypes import wintypes
from typing import Any

import pytest

from magnet.desktop import icon as module
from magnet.desktop.icon import Look, TrayIcon, TrayState, win32
from tests.unit.test_tray import FakeTray

pytestmark = pytest.mark.windows

if sys.platform != "win32":
    pytest.skip("needs Windows", allow_module_level=True)


def wait_for(check: Callable[[], object], seconds: float = 10) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.02)
    return False


def test_the_icon_its_clicks_and_its_menu(monkeypatch: pytest.MonkeyPatch) -> None:
    menus: list[list[str]] = []
    controls = FakeTray()
    tray = TrayIcon(controls, every_s=0.05)
    icon: Any = tray._icon

    def pick(*_: object) -> int:
        """Instead of opening the menu: note what it says and choose "Resume recording"."""
        texts = [item.text for item in icon.menu]
        menus.append(texts)
        return texts.index("Resume recording") + 1

    monkeypatch.setattr(win32, "TrackPopupMenuEx", pick)
    monkeypatch.setattr(win32, "SetForegroundWindow", lambda *_: True)
    tray.start()
    try:
        assert wait_for(lambda: tray.health()["shown"])  # Windows took it

        def click(button: int) -> None:
            win32.PostMessage(icon._hwnd, win32.WM_NOTIFY, 0, button)

        click(win32.WM_LBUTTONUP)
        assert wait_for(lambda: controls.did == ["open"])

        controls.now = TrayState(Look.PAUSED, ("Paused until 15:30",), paused=True)
        click(win32.WM_RBUTTONUP)
        assert wait_for(lambda: controls.did == ["open", "resume"])
        assert menus == [
            [
                "Paused until 15:30", "- - - -", "Open Magnet", "- - - -", "Resume recording",
                "Project focus: none", "- - - -", "Exit (stops recording)",
            ]
        ]  # fmt: skip
        assert tray.health()["errors"] == 0
        assert not icon.lost
    finally:
        tray.stop()
    assert not tray.health()["alive"]


def test_magnet_stops_when_windows_shuts_down(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only this window gets the messages that Windows sends to all of them then."""
    monkeypatch.setattr(module, "_GOODBYE_S", 0.3)
    controls = FakeTray()
    tray = TrayIcon(controls, every_s=0.05)
    icon: Any = tray._icon
    tray.start()
    send = ctypes.WinDLL("user32").SendMessageW
    send.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    try:
        assert send(icon._hwnd, module._WM_QUERYENDSESSION, 0, 0) == 1  # yes, it may
        send(icon._hwnd, module._WM_ENDSESSION, 0, 0)  # but another program said no
        assert controls.did == []
        begin = time.monotonic()
        send(icon._hwnd, module._WM_ENDSESSION, 1, 0)
        assert controls.did == ["leave"]
        assert time.monotonic() - begin >= 0.25  # Windows waits while Magnet stops
        begin = time.monotonic()
        tray.stop()  # by the main thread, meanwhile: it must not wait for this one
        assert time.monotonic() - begin < 0.25
    finally:
        icon.stop()
        tray._thread.join(5)
    assert not tray._thread.is_alive()
