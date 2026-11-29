"""CPU time and memory of a process, without third-party packages (spec §2.8 footprint).

Windows: ``GetProcessTimes`` and ``GetProcessMemoryInfo`` via ctypes. Elsewhere the
current process only, via ``resource``/``os.times`` (enough for tests on CI).

``cpu_percent`` helpers turn two samples into an average:

- ``per_core``  — share of **one** logical CPU (100 % = one core fully busy);
- ``machine``   — share of the whole machine, as Task Manager shows it
  (``per_core / logical CPUs``).
"""

from __future__ import annotations

import os
import sys
import time
from dataclasses import dataclass

MB = 1024 * 1024


@dataclass(frozen=True, slots=True)
class ProcSample:
    wall_s: float  # time.monotonic() when taken
    cpu_s: float  # user + kernel CPU seconds since the process started
    working_set: int  # bytes in RAM now
    peak_working_set: int  # bytes, highest so far
    private: int  # bytes committed to this process alone


def cpu_percent(a: ProcSample, b: ProcSample, *, cpus: int | None = None) -> float:
    """Average CPU between two samples: per core, or per machine when ``cpus`` is given."""
    wall = b.wall_s - a.wall_s
    if wall <= 0:
        return 0.0
    pct = 100.0 * max(0.0, b.cpu_s - a.cpu_s) / wall
    return pct / cpus if cpus else pct


def logical_cpus() -> int:
    return os.cpu_count() or 1


def power_source() -> str:
    """'ac', 'battery' or 'unknown'. CPU-seconds for the same work rise on battery
    (slower cores and clocks), so footprint results must say which it was."""
    if sys.platform != "win32":
        return "unknown"
    import ctypes

    class _Power(ctypes.Structure):
        _fields_ = [
            ("ACLineStatus", ctypes.c_ubyte),
            ("BatteryFlag", ctypes.c_ubyte),
            ("BatteryLifePercent", ctypes.c_ubyte),
            ("SystemStatusFlag", ctypes.c_ubyte),
            ("BatteryLifeTime", ctypes.c_ulong),
            ("BatteryFullLifeTime", ctypes.c_ulong),
        ]

    st = _Power()
    if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(st)):
        return "unknown"
    return {0: "battery", 1: "ac"}.get(st.ACLineStatus, "unknown")


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _psapi = ctypes.WinDLL("psapi", use_last_error=True)

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    PROCESS_VM_READ = 0x0010
    STILL_ACTIVE = 259

    class _MemCounters(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
            ("PrivateUsage", ctypes.c_size_t),
        ]

    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    _k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _psapi.GetProcessMemoryInfo.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_MemCounters),
        wintypes.DWORD,
    ]

    def _ft(ft: wintypes.FILETIME) -> float:
        return ((ft.dwHighDateTime << 32) | ft.dwLowDateTime) / 1e7  # 100 ns units

    class ProcessMonitor:
        """Samples one process by PID. Use as a context manager (holds a handle)."""

        def __init__(self, pid: int) -> None:
            self.pid = pid
            h = _k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_VM_READ, False, pid)
            if not h:
                # VM_READ is not needed on recent Windows; retry with the minimum right.
                h = _k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not h:
                raise OSError(ctypes.get_last_error(), f"cannot open process {pid}")
            self._h = h

        def alive(self) -> bool:
            code = wintypes.DWORD()
            return bool(_k32.GetExitCodeProcess(self._h, ctypes.byref(code))) and (
                code.value == STILL_ACTIVE
            )

        def sample(self) -> ProcSample:
            c, e, k, u = (wintypes.FILETIME() for _ in range(4))
            if not _k32.GetProcessTimes(self._h, *(ctypes.byref(x) for x in (c, e, k, u))):
                raise OSError(ctypes.get_last_error(), "GetProcessTimes failed")
            mem = _MemCounters()
            mem.cb = ctypes.sizeof(mem)
            if not _psapi.GetProcessMemoryInfo(self._h, ctypes.byref(mem), mem.cb):
                raise OSError(ctypes.get_last_error(), "GetProcessMemoryInfo failed")
            return ProcSample(
                wall_s=time.monotonic(),
                cpu_s=_ft(k) + _ft(u),
                working_set=mem.WorkingSetSize,
                peak_working_set=mem.PeakWorkingSetSize,
                private=mem.PrivateUsage,
            )

        def close(self) -> None:
            if self._h:
                _k32.CloseHandle(self._h)
                self._h = None

        def __enter__(self) -> ProcessMonitor:
            return self

        def __exit__(self, *_exc: object) -> None:
            self.close()

else:  # pragma: no cover - CI on other systems: own process only
    import resource

    class ProcessMonitor:  # type: ignore[no-redef]
        def __init__(self, pid: int) -> None:
            if pid != os.getpid():
                raise OSError("only the current process can be sampled on this system")
            self.pid = pid

        def alive(self) -> bool:
            return True

        def sample(self) -> ProcSample:
            t = os.times()
            rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024
            return ProcSample(time.monotonic(), t.user + t.system, rss, rss, rss)

        def close(self) -> None:
            pass

        def __enter__(self) -> ProcessMonitor:
            return self

        def __exit__(self, *_exc: object) -> None:
            pass
