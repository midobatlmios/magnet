"""The process that reads documents: ``python -m magnet.text.worker`` (D69).

It gets the bytes of one file after the other from ``reader.py`` and gives the text back.
It never opens a file. If one makes it hang, it is stopped from outside; its memory is
limited by Windows. It ends by itself when Magnet does, because its input closes.

A request is a line of JSON (``kind``, ``size``, ``more``) and then the bytes. An answer is
one line of JSON.
"""

from __future__ import annotations

import json
import sys
from dataclasses import asdict
from typing import Any

from magnet.text.documents import DocumentText, Problem, Unreadable, office, plain
from magnet.text.pdf import pdf

MAX_MEMORY = 768 * 1024 * 1024


def limit_memory(size: int) -> bool:
    """From here on, asking Windows for more than ``size`` fails: a ``MemoryError``."""
    if sys.platform != "win32":  # pragma: no cover
        return False
    import ctypes
    from ctypes import wintypes

    class Basic(ctypes.Structure):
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

    class Extended(ctypes.Structure):
        _fields_ = (
            ("basic", Basic),
            ("io", ctypes.c_uint64 * 6),
            ("process_memory", ctypes.c_size_t),
            ("job_memory", ctypes.c_size_t),
            ("peak_process", ctypes.c_size_t),
            ("peak_job", ctypes.c_size_t),
        )

    process_memory, extended_limits = 0x100, 9
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    k32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    job = k32.CreateJobObjectW(None, None)  # stays open as long as the process lives
    limits = Extended()
    limits.basic.flags = process_memory
    limits.process_memory = size
    return bool(
        job
        and k32.SetInformationJobObject(
            job, extended_limits, ctypes.byref(limits), ctypes.sizeof(limits)
        )
        and k32.AssignProcessToJobObject(job, k32.GetCurrentProcess())
    )


def read(kind: str, data: bytes, more: bool) -> DocumentText:
    if kind == "pdf":
        return pdf(data)
    if kind == "office":
        return office(data)
    return plain(data, more=more)


def answer(kind: str, data: bytes, more: bool) -> dict[str, Any]:
    try:
        return asdict(read(kind, data, more))
    except Unreadable as exc:
        return {"problem": exc.problem}
    except MemoryError:
        return {"problem": Problem.TOO_MUCH}
    except Exception:  # never its message: it can quote the file
        return {"problem": Problem.DAMAGED}


def main() -> int:
    source, target = sys.stdin.buffer, sys.stdout.buffer
    if not limit_memory(MAX_MEMORY):
        return 1  # without the limit nothing is read
    target.write(b"ready\n")
    target.flush()
    while line := source.readline():
        request = json.loads(line)
        data = source.read(request["size"])
        if len(data) != request["size"]:
            break  # Magnet ended
        target.write(json.dumps(answer(request["kind"], data, request["more"])).encode() + b"\n")
        target.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
