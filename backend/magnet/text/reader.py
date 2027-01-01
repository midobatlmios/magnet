"""Reads the text of one document, without risk for Magnet (roadmap M7.4, D69).

Magnet reads the bytes of the file and closes it at once, as for the hashes (D57): while a
file is open, its folder cannot be renamed. What is in the bytes is worked out by another
process (``worker.py``), which is stopped when it takes too long and started again for the
next file.

Whether the file may be read at all is asked before, with ``TextAccess.refusal``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path

from magnet.core.logging import get_logger
from magnet.files.metadata import read_head, read_whole
from magnet.text.documents import DocumentText, Problem, Unreadable
from magnet.text.permission import TextKind

log = get_logger(__name__)

MAX_BYTES = 50 * 1024 * 1024
PLAIN_BYTES = 1024 * 1024  # of plain text the beginning is enough
TIMEOUT_S = 30.0
START_TIMEOUT_S = 60.0  # the first start after an update can be slow
WORKER = ("-m", "magnet.text.worker")
_NO_WINDOW = 0x08000000
_VENV_ENV = "__PYVENV_LAUNCHER__"


class DocumentReader:
    """One file at a time. ``close`` ends the process; the next file starts a new one."""

    def __init__(self, timeout_s: float = TIMEOUT_S, worker: tuple[str, ...] = WORKER) -> None:
        self._timeout = timeout_s
        self._worker = worker
        self._process: subprocess.Popen[bytes] | None = None
        self._lock = threading.Lock()

    def read(self, path: str, kind: TextKind) -> DocumentText:
        """Raises ``Unreadable`` with the reason."""
        data, more = _bytes(path, kind)
        request = json.dumps({"kind": kind, "size": len(data), "more": more}).encode() + b"\n"
        with self._lock:
            answer = json.loads(self._ask(request, data))
            if answer.get("problem") == Problem.TOO_MUCH:
                self._end()  # start the next file with empty memory
        if "problem" in answer:
            raise Unreadable(Problem(answer["problem"]))
        return DocumentText(answer["body"], answer["cut"], tuple(answer["scanned"]))

    def close(self) -> None:
        with self._lock:
            self._end()

    def _ask(self, request: bytes, data: bytes) -> bytes:
        process = self._process
        if process is None or process.poll() is not None:
            self._end()
            process = self._start()
        line, late = _in_time(process, self._timeout, request, data)
        if not line.endswith(b"\n"):
            self._end()
            log.warning("reading a document was given up", extra={"too_slow": late})
            raise Unreadable(Problem.TOO_SLOW if late else Problem.NOT_NOW)
        return line

    def _start(self) -> subprocess.Popen[bytes]:
        program, env = sys.executable, dict(os.environ)
        real = getattr(sys, "_base_executable", program)
        if real != program:  # a venv: without its starter, as in launch.py (D60)
            program, env[_VENV_ENV] = real, program
        try:
            process = subprocess.Popen(  # noqa: S603 - our own interpreter and module
                [program, *self._worker],
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                creationflags=_NO_WINDOW if sys.platform == "win32" else 0,
            )
        except OSError as exc:
            log.error("the process that reads documents does not start")
            raise Unreadable(Problem.NOT_NOW) from exc
        self._process = process
        line, _ = _in_time(process, START_TIMEOUT_S)
        if line.strip() != b"ready":
            self._end()
            log.error("the process that reads documents does not start")
            raise Unreadable(Problem.NOT_NOW)
        return process

    def _end(self) -> None:
        process, self._process = self._process, None
        if process is None:
            return
        process.kill()
        for pipe in (process.stdin, process.stdout):
            if pipe is not None:
                try:
                    pipe.close()
                except OSError:  # what was not sent yet
                    log.debug("a pipe to a stopped process was not empty")
        process.wait()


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


def _bytes(path: str, kind: TextKind) -> tuple[bytes, bool]:
    try:
        size = Path(path).stat().st_size
    except OSError as exc:
        raise Unreadable(Problem.NOT_NOW) from exc
    if kind is TextKind.PLAIN:
        data, more = read_head(path, PLAIN_BYTES), size > PLAIN_BYTES
    elif size > MAX_BYTES:
        raise Unreadable(Problem.TOO_LARGE)
    else:
        data, more = read_whole(path, MAX_BYTES), False
    if data is None:
        raise Unreadable(Problem.NOT_NOW)
    return data, more
