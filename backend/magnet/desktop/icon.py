"""The icon next to the clock and its menu (spec §8.7, §12: pystray and Pillow; D50).

What it shows and does is in ``tray.py``. The icon has its own thread, on which the menu
opens and its actions run. A second thread keeps the icon up to date: a pause or a focus
also ends by itself, and Magnet can be paused on the page or with ``magnet pause``.
"""

from __future__ import annotations

import contextlib
import ctypes
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Any, Protocol

import pystray  # type: ignore[import-untyped]
from PIL import Image, ImageDraw
from pystray._util import win32  # type: ignore[import-untyped]

from magnet.collectors.periodic import PeriodicThread
from magnet.core.errors import MagnetError
from magnet.core.logging import get_logger

log = get_logger(__name__)

REFRESH_S = 2.0
_START_S = 10.0
_GOODBYE_S = 4.5  # Windows waits five seconds for a program when the user signs out
_TOOLTIP, _MESSAGE = 127, 255  # characters Windows has room for


class Look(StrEnum):
    RECORDING = "recording"
    FOCUS = "focus"
    PAUSED = "paused"
    PROBLEM = "problem"


@dataclass(frozen=True, slots=True)
class Choice:
    id: int
    name: str


@dataclass(frozen=True, slots=True)
class TrayState:
    look: Look
    lines: tuple[str, ...]  # what is going on, the most important first
    paused: bool = False
    projects: tuple[Choice, ...] = ()
    focus: Choice | None = None
    focus_until: str = ""


class Controls(Protocol):
    """``tray.Tray`` is the real one."""

    def state(self, *, fresh: bool = False) -> TrayState: ...

    def open_page(self) -> None: ...

    def pause(self, minutes: int | None) -> None: ...

    def resume(self) -> None: ...

    def focus(self, project_id: int | None) -> None: ...

    def leave(self) -> None: ...


# ------------------------------------------------------------------ the picture

# Readable on a dark and on a light taskbar (at least 3:1).
_BLUE, _TIP, _GREY = "#4f7df3", "#a9b8dd", "#8a8a8a"
_FOCUS, _PROBLEM, _ON_BADGE = "#1f9d55", "#e0572a", "#ffffff"
_SCALE = 8  # drawn large, then made small: smooth edges


def draw(look: Look) -> Image.Image:
    """A horseshoe magnet; grey when paused, with a sign in the corner when it matters."""
    image = Image.new("RGBA", (32 * _SCALE, 32 * _SCALE))
    pen = ImageDraw.Draw(image)
    clear = (0, 0, 0, 0)

    def box(x0: float, y0: float, x1: float, y1: float) -> tuple[float, float, float, float]:
        return x0 * _SCALE, y0 * _SCALE, x1 * _SCALE - 1, y1 * _SCALE - 1

    body = _GREY if look is Look.PAUSED else _BLUE
    pen.pieslice(box(3, 5, 29, 31), 0, 180, fill=body)
    pen.pieslice(box(11, 13, 21, 23), 0, 180, fill=clear)
    for x in (3, 21):
        pen.rectangle(box(x, 2, x + 8, 18), fill=body)
        pen.rectangle(box(x, 2, x + 8, 8), fill=_TIP)

    if look is Look.FOCUS:
        pen.ellipse(box(17, 17, 33, 33), fill=clear)
        pen.ellipse(box(19, 19, 31, 31), fill=_FOCUS)
    elif look is not Look.RECORDING:
        pen.ellipse(box(13, 13, 33, 33), fill=clear)
        pen.ellipse(box(15, 15, 32, 32), fill=_GREY if look is Look.PAUSED else _PROBLEM)
        if look is Look.PAUSED:
            pen.rectangle(box(20, 19, 22.5, 28), fill=_ON_BADGE)
            pen.rectangle(box(24.5, 19, 27, 28), fill=_ON_BADGE)
        else:
            pen.rectangle(box(22, 18, 25, 25), fill=_ON_BADGE)
            pen.rectangle(box(22, 26.5, 25, 29.5), fill=_ON_BADGE)
    return image.resize((64, 64), Image.Resampling.LANCZOS)


# ------------------------------------------------------------------ the icon


_WM_QUERYENDSESSION, _WM_ENDSESSION = 0x0011, 0x0016


class _WindowsIcon(pystray.Icon):
    """pystray's icon with three things it leaves out (its private methods, so its version
    is pinned in ``pyproject.toml``):

    - It does not notice when Windows refuses the icon. That happens right after login,
      while the taskbar is still starting, which is when Magnet starts.
    - Its menu is as old as the last click in it.
    - Asked by Windows whether the PC may shut down, it answers no.
    """

    lost = False  # Windows did not take the last message
    before_menu: Callable[[], None] | None = None
    session_ends: Callable[[], None] | None = None

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._message_handlers[_WM_QUERYENDSESSION] = lambda *_: True
        self._message_handlers[_WM_ENDSESSION] = self._on_end_session

    def _on_end_session(self, really: int, _why: int) -> None:
        if really and self.session_ends is not None:
            self.session_ends()

    def _message(self, code: int, flags: int, **data: Any) -> None:
        shape = win32.NOTIFYICONDATAW
        what = shape(cbSize=ctypes.sizeof(shape), hWnd=self._hwnd, uFlags=flags, **data)
        taken = bool(win32.Shell_NotifyIcon(code, what))
        if self.visible or code == win32.NIM_ADD:
            self.lost = not taken

    def _on_notify(self, wparam: int, lparam: int) -> None:
        if lparam == win32.WM_RBUTTONUP and self.before_menu is not None:
            self.before_menu()
        super()._on_notify(wparam, lparam)


class TrayIcon:
    def __init__(
        self,
        controls: Controls,
        make: Callable[..., Any] = _WindowsIcon,
        every_s: float = REFRESH_S,
    ) -> None:
        self._controls = controls
        self._errors = 0
        self._last_error: str | None = None
        self._lock = threading.Lock()
        self._state = TrayState(Look.RECORDING, ("Starting",))
        self._pictures = {look: draw(look) for look in Look}
        self._drawn = self._state.look
        self._icon = make("Magnet", self._pictures[self._drawn], "Magnet")
        self._icon.before_menu = lambda: self.refresh(menu=True)
        self._icon.session_ends = self._session_ends
        self._ending = False
        self._ready = threading.Event()
        # pystray's helper thread is made by this one and becomes a daemon too: after a
        # failure neither can keep Magnet's process alive.
        self._thread = threading.Thread(target=self._run, name="tray", daemon=True)
        self._refresher = PeriodicThread(
            self.refresh, every_s, name="tray-refresh", run_immediately=True
        )

    def start(self) -> TrayIcon:
        self.refresh(menu=True, show=False)
        self._thread.start()
        for _ in range(int(_START_S / 0.05)):
            if self._ready.wait(0.05):
                self._refresher.start()
                return self
            if not self._thread.is_alive():
                break
        raise MagnetError("the tray icon could not start")

    def _session_ends(self) -> None:
        """Sign-out or shutdown. Windows ends the process as soon as this returns, so it
        waits here while the main thread stops Magnet, and disappears with the process."""
        self._ending = True
        self._controls.leave()
        time.sleep(_GOODBYE_S)

    def stop(self) -> None:
        self._refresher.stop()
        if self._ending:
            return  # its thread is holding Windows off: waiting for it would cost the time
        self._icon.stop()
        self._thread.join(5)

    def health(self) -> dict[str, Any]:
        return {
            "alive": self._thread.is_alive() and self._refresher.is_alive,
            "shown": bool(self._icon.visible and not self._icon.lost),
            "errors": self._errors + self._refresher.errors,
            "last_error": self._last_error or self._refresher.last_error,
        }

    def refresh(self, *, menu: bool = False, show: bool = True) -> None:
        """``menu``: also make the menu again. Only the icon's own thread may do that,
        because Windows shows the menu from there."""
        with self._lock:
            state = self._read(fresh=menu)
            if menu:
                self._icon.menu = pystray.Menu(*self._items(state))
            if state.look is not self._drawn:
                self._icon.icon = self._pictures[state.look]
                self._drawn = state.look
            self._icon.title = _tooltip(state)
            if show:
                if self._icon.lost:
                    self._icon.visible = False
                self._icon.visible = True

    def _run(self) -> None:
        try:
            _sharp_menu()
            self._icon.run(setup=lambda _: self._ready.set())
        except Exception:
            log.exception("the tray icon stopped")

    def _read(self, *, fresh: bool) -> TrayState:
        try:
            self._state = self._controls.state(fresh=fresh)
        except Exception as exc:
            self._failed(exc)
            self._state = replace(
                self._state, look=Look.PROBLEM, lines=("Magnet cannot read its own data",)
            )
        return self._state

    def _failed(self, exc: Exception) -> None:
        self._errors += 1
        said = f"{type(exc).__name__}: {exc}"
        if said != self._last_error:  # not the same line every two seconds
            log.error("something in the tray failed", exc_info=exc)
        self._last_error = said

    # ------------------------------------------------------------ the menu

    def _items(self, state: TrayState) -> list[Any]:
        item, line, c = pystray.MenuItem, pystray.Menu.SEPARATOR, self._controls
        if state.paused:
            recording = [item("Resume recording", self._do(c.resume))]
        else:
            recording = [
                item("Pause for 1 hour", self._do(lambda: c.pause(60))),
                item("Pause until I resume", self._do(lambda: c.pause(None))),
            ]
        return [
            *(item(_label(text), None, enabled=False) for text in state.lines),
            line,
            item("Open Magnet", self._do(c.open_page), default=True),  # also a left click
            line,
            *recording,
            item(_label(_focus(state)), pystray.Menu(*self._projects(state))),
            line,
            item("Exit (stops recording)", self._do(c.leave)),
        ]

    def _projects(self, state: TrayState) -> list[Any]:
        item = pystray.MenuItem
        if not state.projects:
            return [item("No projects yet", None, enabled=False)]

        def choice(text: str, project: Choice | None) -> Any:
            return item(
                text,
                self._do(lambda: self._controls.focus(None if project is None else project.id)),
                checked=lambda _: project == state.focus,
                radio=True,
            )

        return [
            choice("None", None),
            pystray.Menu.SEPARATOR,
            *(choice(_label(p.name), p) for p in state.projects),
        ]

    def _do(self, work: Callable[[], object]) -> Callable[[], None]:
        """An action of the menu: nobody sees a log line, so a failure is said."""

        def action() -> None:
            try:
                work()
            except MagnetError as exc:
                self._say(str(exc))
            except Exception as exc:
                self._failed(exc)
                self._say("That did not work. To see more: magnet status")
            self.refresh(menu=True)

        return action

    def _say(self, text: str) -> None:
        text = text[:1].upper() + text[1:]
        self._icon.notify(_short(text, _MESSAGE), "Magnet")


def _focus(state: TrayState) -> str:
    if state.focus is None:
        return "Project focus: none"
    return f"Project focus: {_short(state.focus.name, 40)} {state.focus_until}"


def _tooltip(state: TrayState) -> str:
    lines = ["Magnet", *state.lines]
    if state.focus is not None:
        lines.append(f"Focus: {_short(state.focus.name, 40)} {state.focus_until}")
    return _short("\n".join(lines), _TOOLTIP)


def _label(text: str) -> str:
    """Text for a menu, where a single "&" would underline the next letter."""
    return _short(" ".join(text.split()), 70).replace("&", "&&")


def _short(text: str, most: int) -> str:
    return text if len(text) <= most else text[: most - 1].rstrip() + "…"


def _sharp_menu() -> None:
    """On a scaled screen Windows would stretch the menu of this thread, and blur it."""
    with contextlib.suppress(AttributeError, OSError):  # needs Windows 10 1703
        per_monitor = ctypes.c_void_p(-4)
        ctypes.WinDLL("user32").SetThreadDpiAwarenessContext(per_monitor)
