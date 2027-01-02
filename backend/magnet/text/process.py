"""A process that works out the text of files, one after the other (D69, D70).

Two of them exist: our own Python for documents and Windows PowerShell for pictures. Both
get bytes, never a path. A request is one line of JSON and then the bytes; an answer is one
line of JSON, and the first line is ``ready``.

Windows limits the memory, and ends the process when Magnet is gone, even if it hangs.
"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from collections.abc import Mapping, Sequence
from typing import Any

from magnet.core.logging import get_logger
from magnet.text.documents import Problem, Unreadable

log = get_logger(__name__)

MAX_MEMORY = 768 * 1024 * 1024
START_TIMEOUT_S = 60.0  # the first start after an update can be slow
_NO_WINDOW = 0x08000000
_BELOW_NORMAL = 0x00004000  # everything the user does goes first


class TextProcess:
    """Started by the first file. ``close`` ends it; the next file starts a new one."""

    def __init__(
        self,
        name: str,
        command: Sequence[str],
        env: Mapping[str, str],
        timeout_s: float,
        max_memory: int = MAX_MEMORY,
    ) -> None:
        self.name = name
        self.command = list(command)
        self.timeout_s = timeout_s
        self._env = dict(env)
        self._max_memory = max_memory
        self._process: subprocess.Popen[bytes] | None = None
        self._job: _Job | None = None
        self._lock = threading.Lock()
        self._cancelled = False
        self._cpu_before = 0.0  # of processes that ended

    @property
    def pid(self) -> int | None:
        return self._process.pid if self._process is not None else None

    def ask(self, request: Mapping[str, object], data: bytes) -> dict[str, Any]:
        """Raises ``Unreadable`` with the reason."""
        header = json.dumps({**request, "size": len(data)}).encode() + b"\n"
        with self._lock:
            process = self._process
            if process is None or process.poll() is not None:
                self._end()
                process = self._start()
            line, late = _in_time(process, self.timeout_s, header, data)
            if not line.endswith(b"\n"):
                self._end()
                log.warning("reading a file was given up", extra={"by": self.name, "late": late})
                raise Unreadable(Problem.TOO_SLOW if late else Problem.NOT_NOW)
            answer: dict[str, Any] = json.loads(line)
            if answer.get("problem") == Problem.TOO_MUCH:
                self._end()  # start the next file with empty memory
        if "problem" in answer:
            raise Unreadable(Problem(answer["problem"]))
        return answer

    def cancel(self) -> None:
        """Stop in the middle of a file, and start no more. ``close`` tidies up after it."""
        self._cancelled = True
        process = self._process
        if process is not None:
            process.kill()

    def close(self) -> None:
        with self._lock:
            self._end()

    def cpu_s(self) -> float:
        """CPU time of all processes so far. Not to be asked while one reads a file."""
        with self._lock:
            return self._cpu_before + (self._job.cpu_s() if self._job is not None else 0.0)

    def _start(self) -> subprocess.Popen[bytes]:
        if self._cancelled:
            raise Unreadable(Problem.NOT_NOW)
        try:
            process = subprocess.Popen(  # noqa: S603 - our own programs, see reader.py
                self.command,
                env=self._env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                creationflags=_NO_WINDOW | _BELOW_NORMAL if sys.platform == "win32" else 0,
            )
        except OSError as exc:
            raise self._does_not_start(Problem.NOT_STARTED) from exc
        self._process = process
        self._job = _Job.around(process.pid, self._max_memory)
        if self._job is None:  # without the limits nothing is read
            raise self._does_not_start(Problem.NOT_STARTED)
        if self._cancelled:  # between the two looks at it
            self._end()
            raise Unreadable(Problem.NOT_NOW)
        line, _ = _in_time(process, START_TIMEOUT_S)
        if line.strip() != b"ready":
            none = line.strip() == b"no recogniser"
            raise self._does_not_start(Problem.NO_RECOGNISER if none else Problem.NOT_STARTED)
        return process

    def _does_not_start(self, problem: Problem) -> Unreadable:
        self._end()
        log.error(
            "a process that reads files does not start", extra={"by": self.name, "why": problem}
        )
        return Unreadable(problem)

    def _end(self) -> None:
        process, self._process = self._process, None
        job, self._job = self._job, None
        if process is not None:
            process.kill()
            for pipe in (process.stdin, process.stdout):
                if pipe is not None:
                    try:
                        pipe.close()
                    except OSError:  # what was not sent yet
                        log.debug("a pipe to a stopped process was not empty")
            process.wait()
        if job is not None:
            self._cpu_before += job.cpu_s()
            job.close()


def _in_time(process: subprocess.Popen[bytes], limit_s: float, *send: bytes) -> tuple[bytes, bool]:
    """Send, and wait for one line. Late means that the process was stopped."""
    assert process.stdin is not None and process.stdout is not None  # noqa: S101
    late = threading.Event()

    def stop() -> None:
        late.set()
        process.kill()

    timer = threading.Timer(limit_s, stop)
    timer.daemon = True
    timer.start()
    try:
        for data in send:
            process.stdin.write(data)
        process.stdin.flush()
        return process.stdout.readline(), late.is_set()
    except OSError:  # it ended while we were sending
        return b"", late.is_set()
    finally:
        timer.cancel()


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    class _Basic(ctypes.Structure):
        _fields_ = (
            ("per_process_time", ctypes.c_int64),
            ("per_job_time", ctypes.c_int64),
            ("flags", wintypes.DWORD),
            ("min_working_set", ctypes.c_size_t),
            ("max_working_set", ctypes.c_size_t),
            ("active_processes", wintypes.DWORD),
            ("affinity", ctypes.c_size_t),
            ("priority", wintypes.DWORD),
            ("scheduling", wintypes.DWORD),
        )

    class _Extended(ctypes.Structure):
        _fields_ = (
            ("basic", _Basic),
            ("io", ctypes.c_uint64 * 6),
            ("process_memory", ctypes.c_size_t),
            ("job_memory", ctypes.c_size_t),
            ("peak_process", ctypes.c_size_t),
            ("peak_job", ctypes.c_size_t),
        )

    class _Accounting(ctypes.Structure):
        _fields_ = (
            ("user", ctypes.c_int64),  # in 100 ns
            ("kernel", ctypes.c_int64),
            ("user_period", ctypes.c_int64),
            ("kernel_period", ctypes.c_int64),
            ("faults", wintypes.DWORD),
            ("processes", wintypes.DWORD),
            ("active", wintypes.DWORD),
            ("terminated", wintypes.DWORD),
        )

    _ACCOUNTING = 1
    _LIMIT_PROCESS_MEMORY, _LIMIT_KILL_ON_CLOSE, _EXTENDED_LIMITS = 0x100, 0x2000, 9
    _TERMINATE, _SET_QUOTA = 0x0001, 0x0100
    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.CreateJobObjectW.restype = wintypes.HANDLE
    _k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    _k32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    _k32.QueryInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.c_void_p,
    ]
    _k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]

    class _Job:
        """A Windows job object. The process ends when the last handle to it is closed, which
        Windows also does when Magnet crashes."""

        def __init__(self, handle: int) -> None:
            self._handle = handle

        @classmethod
        def around(cls, pid: int, max_memory: int) -> _Job | None:
            handle = _k32.CreateJobObjectW(None, None)
            if not handle:
                return None
            limits = _Extended()
            limits.basic.flags = _LIMIT_PROCESS_MEMORY | _LIMIT_KILL_ON_CLOSE
            limits.process_memory = max_memory
            process = _k32.OpenProcess(_TERMINATE | _SET_QUOTA, False, pid)
            done = (
                process
                and _k32.SetInformationJobObject(
                    handle, _EXTENDED_LIMITS, ctypes.byref(limits), ctypes.sizeof(limits)
                )
                and _k32.AssignProcessToJobObject(handle, process)
            )
            if process:
                _k32.CloseHandle(process)
            if not done:
                _k32.CloseHandle(handle)
                return None
            return cls(handle)

        def cpu_s(self) -> float:
            """Of everything that ran in it, also what ended."""
            used = _Accounting()
            done = _k32.QueryInformationJobObject(
                self._handle, _ACCOUNTING, ctypes.byref(used), ctypes.sizeof(used), None
            )
            return (used.user + used.kernel) / 1e7 if done else 0.0

        def close(self) -> None:
            _k32.CloseHandle(self._handle)

else:  # pragma: no cover

    class _Job:
        @classmethod
        def around(cls, pid: int, max_memory: int) -> _Job | None:
            return None

        def cpu_s(self) -> float:
            return 0.0

        def close(self) -> None: ...
