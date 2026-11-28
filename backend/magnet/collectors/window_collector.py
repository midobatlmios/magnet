"""Window collector: turns window events into ``WindowObservation``s (spec §5.2).

Split in two so the logic is testable without a desktop:

- ``WindowCollector`` — pure logic. Given window events (from hooks, the poll
  safety net, or a test), it looks the window up through a ``WindowApi`` and
  emits observations. Knows nothing about projects or storage.
- ``WinEventHookThread`` — Windows only: installs ``SetWinEventHook`` for
  foreground and name-change events on a dedicated thread that runs its own
  message loop, and feeds them to the collector.

Events kept:

- ``EVENT_SYSTEM_FOREGROUND`` → ``foreground`` observation.
- ``EVENT_OBJECT_NAMECHANGE`` → ``title_change`` only for the *window itself*
  (``OBJID_WINDOW`` / ``CHILDID_SELF``) of the *current foreground* window, and
  only if the title really changed. The raw stream fires for every control on
  every window and would otherwise flood the database.

A process Windows will not describe (access denied) is recorded with no process
name ("unknown process") rather than failing. The title is still subject to the
privacy filter downstream.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import PureWindowsPath
from typing import Protocol

from magnet.core.clock import Clock
from magnet.core.errors import CollectorError
from magnet.core.logging import get_logger
from magnet.core.observations import ContextEvent, WindowObservation

log = get_logger(__name__)

EVENT_SYSTEM_FOREGROUND = 0x0003
EVENT_OBJECT_NAMECHANGE = 0x800C
OBJID_WINDOW = 0
CHILDID_SELF = 0


class WindowApi(Protocol):
    """Read-only window queries. ``win32.Win32WindowApi`` is the real one."""

    def foreground_window(self) -> int: ...
    def window_title(self, hwnd: int) -> str | None: ...
    def window_pid(self, hwnd: int) -> int | None: ...
    def process_image(self, pid: int) -> str | None: ...


@dataclass(frozen=True, slots=True)
class WindowInfo:
    hwnd: int
    pid: int | None
    exe_path: str | None
    process_name: str | None
    title: str | None


@dataclass(slots=True)
class CollectorHealth:
    events: int = 0  # raw events received
    emitted: int = 0  # observations handed on
    errors: int = 0
    last_event_ms: int | None = None
    last_error: str | None = None


Emit = Callable[[WindowObservation], object]


class WindowCollector:
    """Thread-safe: hook thread and poll thread may both call it."""

    def __init__(self, api: WindowApi, emit: Emit, clock: Clock) -> None:
        self._api = api
        self._emit = emit
        self._clock = clock
        self._lock = threading.Lock()
        self._current: WindowInfo | None = None
        self.health = CollectorHealth()

    @property
    def current(self) -> WindowInfo | None:
        return self._current

    # ------------------------------------------------------------ lookups

    def describe(self, hwnd: int) -> WindowInfo:
        pid = exe = name = title = None
        try:
            pid = self._api.window_pid(hwnd)
            exe = self._api.process_image(pid) if pid else None
            name = PureWindowsPath(exe).name if exe else None
            title = self._api.window_title(hwnd)
        except Exception as exc:  # a lookup must never kill the hook thread
            self._note_error(f"describe failed: {type(exc).__name__}")
        return WindowInfo(hwnd=hwnd, pid=pid, exe_path=exe, process_name=name, title=title)

    # ------------------------------------------------------------ event entry points

    def on_winevent(self, event: int, hwnd: int, id_object: int, id_child: int) -> None:
        """Entry point for raw WinEvents (called on the hook thread)."""
        self.health.events += 1
        self.health.last_event_ms = self._clock.now_ms()
        if event == EVENT_SYSTEM_FOREGROUND:
            self.on_foreground(hwnd)
        elif event == EVENT_OBJECT_NAMECHANGE:
            self.on_name_change(hwnd, id_object, id_child)

    def on_foreground(self, hwnd: int) -> None:
        if not hwnd:
            return
        info = self.describe(hwnd)
        with self._lock:
            self._current = info
        self._send(ContextEvent.FOREGROUND, info)

    def on_name_change(self, hwnd: int, id_object: int, id_child: int) -> None:
        if id_object != OBJID_WINDOW or id_child != CHILDID_SELF:
            return  # a control inside some window, not the window's own title
        with self._lock:
            current = self._current
        if current is None or hwnd != current.hwnd:
            return  # not the foreground window
        try:
            title = self._api.window_title(hwnd)
        except Exception as exc:
            self._note_error(f"title lookup failed: {type(exc).__name__}")
            return
        if title == current.title:
            return  # same text re-set; nothing changed
        info = WindowInfo(
            hwnd=current.hwnd,
            pid=current.pid,
            exe_path=current.exe_path,
            process_name=current.process_name,
            title=title,
        )
        with self._lock:
            if self._current is not current:
                return  # foreground moved on while we looked
            self._current = info
        self._send(ContextEvent.TITLE_CHANGE, info)

    # ------------------------------------------------------------ internals

    def _send(self, event: ContextEvent, info: WindowInfo) -> None:
        obs = WindowObservation(
            ts=self._clock.now_ms(),
            event=event,
            process_name=info.process_name,
            exe_path=info.exe_path,
            pid=info.pid,
            hwnd=info.hwnd,
            window_title=info.title,
        )
        try:
            self._emit(obs)
            self.health.emitted += 1
        except Exception as exc:  # storage trouble must not kill the hook thread
            self._note_error(f"emit failed: {type(exc).__name__}: {exc}")

    def _note_error(self, message: str) -> None:
        self.health.errors += 1
        self.health.last_error = message
        log.warning("window collector error", extra={"error": message})


# ------------------------------------------------------------------ hook thread

WinEventHandler = Callable[[int, int, int, int], None]


class WinEventHookThread:
    """Runs ``SetWinEventHook`` + a message loop on its own thread (Windows only)."""

    def __init__(self, handler: WinEventHandler, name: str = "magnet-winevent") -> None:
        self._handler = handler
        self._thread = threading.Thread(target=self._run, name=name, daemon=True)
        self._ready = threading.Event()
        self._thread_id: int | None = None
        self._error: BaseException | None = None

    @property
    def is_alive(self) -> bool:
        return self._thread.is_alive()

    def start(self, timeout_s: float = 5.0) -> WinEventHookThread:
        self._thread.start()
        if not self._ready.wait(timeout_s):
            raise CollectorError("window hooks did not start in time")
        if self._error is not None:
            raise CollectorError(f"window hooks failed: {self._error}") from self._error
        log.info("window hooks installed")
        return self

    def stop(self, timeout_s: float = 5.0) -> None:
        if self._thread_id is None or not self._thread.is_alive():
            return
        from magnet.collectors import win32

        win32.user32.PostThreadMessageW(self._thread_id, win32.WM_QUIT, 0, 0)
        self._thread.join(timeout_s)
        if self._thread.is_alive():
            raise CollectorError("window hook thread did not stop")
        log.info("window hooks removed")

    def _run(self) -> None:
        import ctypes
        from ctypes import wintypes

        from magnet.collectors import win32

        hooks: list[int] = []

        def callback(
            _hook: int,
            event: int,
            hwnd: int | None,
            id_object: int,
            id_child: int,
            _thread: int,
            _time: int,
        ) -> None:
            try:
                self._handler(int(event), int(hwnd or 0), int(id_object), int(id_child))
            except Exception:  # never let an exception escape into Windows
                log.exception("window event handler failed")

        proc = win32.WINEVENTPROC(callback)  # keep a reference for the thread's life
        try:
            msg = wintypes.MSG()
            # Create this thread's message queue before anyone posts WM_QUIT to it.
            win32.user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, win32.PM_NOREMOVE)
            self._thread_id = int(win32.kernel32.GetCurrentThreadId())
            flags = win32.WINEVENT_OUTOFCONTEXT | win32.WINEVENT_SKIPOWNPROCESS
            for event in (win32.EVENT_SYSTEM_FOREGROUND, win32.EVENT_OBJECT_NAMECHANGE):
                hook = win32.user32.SetWinEventHook(event, event, None, proc, 0, 0, flags)
                if not hook:
                    raise OSError(ctypes.get_last_error(), f"SetWinEventHook({event:#x}) failed")
                hooks.append(hook)
        except BaseException as exc:
            self._error = exc
            self._ready.set()
            for hook in hooks:
                win32.user32.UnhookWinEvent(hook)
            return

        self._ready.set()
        try:
            while True:
                result = win32.user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if result == 0 or result == -1:  # WM_QUIT or error
                    break
                win32.user32.TranslateMessage(ctypes.byref(msg))
                win32.user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            for hook in hooks:
                win32.user32.UnhookWinEvent(hook)
            del proc
