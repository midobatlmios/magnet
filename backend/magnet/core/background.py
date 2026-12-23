"""Work that must not get in the user's way (spec §2.8): low priority, and not while the
PC is busy."""

from __future__ import annotations

import sys
from collections.abc import Callable

from magnet.core.logging import get_logger

log = get_logger(__name__)

Times = tuple[int, int]  # (idle, total), added up over all cores since the PC started


def lower_thread_priority() -> bool:
    """Lower this thread's CPU and I/O priority (Windows background mode)."""
    if sys.platform != "win32":  # pragma: no cover
        return False
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    # Types must be declared: untyped, the pseudo-handle -2 is passed as a 32-bit int
    # and arrives as an invalid 64-bit handle (ERROR_INVALID_HANDLE) — found in M1.14.
    k32.GetCurrentThread.restype = wintypes.HANDLE
    k32.SetThreadPriority.argtypes = [wintypes.HANDLE, ctypes.c_int]
    k32.SetThreadPriority.restype = wintypes.BOOL
    thread_mode_background_begin = 0x00010000
    if not k32.SetThreadPriority(k32.GetCurrentThread(), thread_mode_background_begin):
        log.warning("could not lower thread priority")
        return False
    return True


def system_times() -> Times | None:
    if sys.platform != "win32":  # pragma: no cover
        return None
    import ctypes
    from ctypes import wintypes

    idle, kernel, user = (wintypes.FILETIME() for _ in range(3))
    refs = (ctypes.byref(t) for t in (idle, kernel, user))
    if not ctypes.WinDLL("kernel32", use_last_error=True).GetSystemTimes(*refs):
        return None
    i, k, u = ((t.dwHighDateTime << 32) | t.dwLowDateTime for t in (idle, kernel, user))
    return i, k + u  # the kernel time includes the idle time


class CpuLoad:
    """How busy the whole PC was between two looks."""

    def __init__(self, times: Callable[[], Times | None] = system_times) -> None:
        self._times = times
        self._last = times()

    def since_last(self) -> float | None:
        """0 (idle) to 1 (every core busy) since the last call; None if not known."""
        before, self._last = self._last, self._times()
        if before is None or self._last is None or self._last[1] <= before[1]:
            return None
        return 1 - (self._last[0] - before[0]) / (self._last[1] - before[1])
