"""Starts Magnet in the background, and again when it crashes (D7, D19, D60).

``pythonw -m magnet run``, the startup entry, is the *launcher*: it starts the engine as a
process of its own, waits for it, and starts it again if it did not end cleanly.

- **A crash** (the engine is gone without a word): again after 10 s, but at most
  ``CRASHES_PER_HOUR`` times in any hour. Then the launcher waits until the hour is over.
- **A start that failed** (the engine said why, in ``logs/startup.log``): nothing was
  recorded yet, so it is tried for as long as it takes, at most every 10 minutes.
- A clean stop ("Exit", sign-out), or an engine that runs already: the launcher ends too.

Without a console nobody sees an error, so a message on the screen tells it when Magnet
does not come up. In a console nothing of this happens: the error is shown there.

**The engine is started without the venv's own starter.** ``Scripts/pythonw.exe`` only
starts the real Python and takes it down when it ends itself. At a shutdown Windows ends
programs without a window first, without asking: the engine died with its starter before it
could stop cleanly (found 2026-12-24).

Standard library only at module level: the import that fails may be any dependency.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import threading
import time
import traceback
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

ENGINE_ENV = "_MAGNET_ENGINE"  # not MAGNET_*: that prefix belongs to the settings
_VENV_ENV = "__PYVENV_LAUNCHER__"  # tells the real Python which venv it belongs to
STARTUP_LOG = "startup.log"
CRASH_LOG = "crash.log"  # where Python was when the process broke down
START_FAILED, CRASHED, AGAIN = "engine start failed", "engine crashed", "engine started again"

# Then every 10 min for as long as it takes: not recording is worse than a log line.
RETRY_DELAYS_S = (10, 30, 60, 120, 300, 600)
CRASH_DELAY_S = 10
CRASHES_PER_HOUR = 3
TELL_AFTER = 3  # failed starts: the first ones often pass by themselves
_HOUR_S = 3600
_CRASH_LOG_MAX, _DETAIL_MAX = 1_000_000, 4_000

EXIT_ALREADY_RUNNING = 4
EXIT_START_FAILED = 5

GO_BACK = "to go back to the last backup, exit Magnet and run: magnet db restore"


def main() -> int:
    if os.environ.pop(ENGINE_ENV, None) is not None:
        return _engine()
    if _windowless():
        for command, work in (("run", Launcher().run), ("open", _open), ("uninstall", _uninstall)):
            if command in sys.argv[1:]:
                return work()
    from magnet.cli import main as cli_main

    return cli_main()


def _windowless() -> bool:
    return sys.stdout is None


def is_damage(error: str) -> bool:
    """SQLite's own words for a broken database file."""
    return any(words in error for words in ("malformed", "not a database"))


# ------------------------------------------------------------------ the log


def startup_log_path() -> Path:
    """Same rule as ``core.config`` (not imported: pydantic may be what is blocked)."""
    data_dir = os.environ.get("MAGNET_DATA_DIR")
    if data_dir:
        return Path(data_dir) / "logs" / STARTUP_LOG
    local = os.environ.get("LOCALAPPDATA")
    base = Path(local) / "Magnet" if local else Path.home() / ".magnet"
    return base / "logs" / STARTUP_LOG


def _log(msg: str, **fields: object) -> None:
    now = datetime.now(UTC).isoformat(timespec="milliseconds")
    level = "WARNING" if msg == AGAIN else "ERROR"
    entry = {"ts": now, "level": level, "msg": msg, **fields}
    try:
        path = startup_log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        pass  # Magnet starts all the same


def read_startup_log(path: Path) -> list[dict[str, Any]]:
    """Its lines, the oldest first; without those that cannot be read."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    out = []
    for line in text.splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            out.append(entry)
    return out


# ------------------------------------------------------------------ the engine's process


def _engine() -> int:
    os.environ.pop(_VENV_ENV, None)  # not for the programs that Magnet starts, like the browser
    _note_where_it_breaks()
    err = io.StringIO()
    try:
        from magnet.cli import main as cli_main

        code = cli_main(out=io.StringIO(), err=err)
        if code in (0, EXIT_ALREADY_RUNNING):
            return code
        error, detail = err.getvalue().strip(), ""
    except Exception as exc:
        error, detail = f"{type(exc).__name__}: {exc}", traceback.format_exc()
    _log(START_FAILED, error=error, detail=detail, pid=os.getpid())
    _leave(EXIT_START_FAILED)
    return EXIT_START_FAILED


def _leave(code: int) -> None:
    """At once: a thread of the half-started engine must not keep the launcher waiting."""
    os._exit(code)


def _note_where_it_breaks() -> None:
    """A crash inside a library leaves no Python error. This notes the functions that ran
    then (no values, so nothing private)."""
    import faulthandler

    try:
        path = startup_log_path().with_name(CRASH_LOG)
        path.parent.mkdir(parents=True, exist_ok=True)
        # Stays open until the process ends
        faulthandler.enable(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND))
    except (OSError, ValueError):
        pass  # Magnet starts all the same


# ------------------------------------------------------------------ the launcher


class Process(Protocol):
    @property
    def pid(self) -> int: ...

    def wait(self) -> int: ...


def start_engine() -> Process:
    program, env = sys.executable, {**os.environ, ENGINE_ENV: "1"}
    real = getattr(sys, "_base_executable", program)
    if real != program:  # a venv; the standard library does it like this too (multiprocessing)
        program, env[_VENV_ENV] = real, program
    return subprocess.Popen(  # noqa: S603 - our own interpreter and arguments
        [program, "-m", "magnet", *sys.argv[1:]],
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
    )


class Launcher:
    def __init__(
        self,
        start: Callable[[], Process] = start_engine,
        *,
        sleep: Callable[[float], object] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._start = start
        self._sleep = sleep
        self._clock = clock
        self._failed = 0  # starts in a row
        self._told = False  # about crashes: one message is enough for a bad day
        self._restarts: deque[float] = deque(maxlen=CRASHES_PER_HOUR)  # after a crash

    def run(self) -> int:
        while True:
            seen, began = _crash_log_size(), self._clock()
            try:
                process = self._start()
                code = process.wait()
            except OSError as exc:  # Windows did not start it at all
                _log(START_FAILED, error=f"{type(exc).__name__}: {exc}", detail="", pid=None)
                code = EXIT_START_FAILED
            if code in (0, EXIT_ALREADY_RUNNING) or _windows_is_closing():
                return code
            if code == EXIT_START_FAILED:
                why, delay = "failed start", self._after_failed_start()
            else:
                why, delay = "crash", self._after_crash(code, self._clock() - began, seen)
            self._sleep(delay)
            if _windows_is_closing():
                return code
            if why == "crash":
                self._restarts.append(self._clock())
            _log(AGAIN, after=why, waited_s=round(delay))

    def _after_failed_start(self) -> float:
        self._failed += 1
        if self._failed == TELL_AFTER:
            lines = read_startup_log(startup_log_path())
            errors = [str(e.get("error")) for e in lines if e.get("msg") == START_FAILED]
            _tell(_cannot_start(errors[-1] if errors else ""))
        return RETRY_DELAYS_S[min(self._failed, len(RETRY_DELAYS_S)) - 1]

    def _after_crash(self, code: int, ran_s: float, seen: int) -> float:
        self._failed = 0
        if ran_s >= _HOUR_S:
            self._told = False
        shown = f"0x{code & 0xFFFFFFFF:08X}" if code < 0 or code > 0xFFFF else str(code)
        _log(CRASHED, code=shown, ran_s=round(ran_s), detail=_crash_log_since(seen))
        now = self._clock()
        if len(self._restarts) < CRASHES_PER_HOUR or now - self._restarts[0] >= _HOUR_S:
            return CRASH_DELAY_S
        wait = max(CRASH_DELAY_S, self._restarts[0] + _HOUR_S - now)
        if not self._told:
            self._told = True
            _tell(_crashes_again(wait))
        return wait


def _crash_log_size() -> int:
    """Before a start. Begins a new file when the old one has grown large."""
    path = startup_log_path().with_name(CRASH_LOG)
    try:
        size = path.stat().st_size
        if size > _CRASH_LOG_MAX:
            path.unlink()
            return 0
    except OSError:
        return 0
    return size


def _crash_log_since(size: int) -> str:
    try:
        with startup_log_path().with_name(CRASH_LOG).open("rb") as fh:
            fh.seek(size)
            return fh.read(_DETAIL_MAX).decode("utf-8", errors="replace")
    except OSError:
        return ""


def _windows_is_closing() -> bool:
    """Sign-out or shutdown: whatever ends now did not crash."""
    if sys.platform != "win32":  # pragma: no cover
        return False
    import ctypes

    shutting_down = 0x2000
    return bool(ctypes.WinDLL("user32").GetSystemMetrics(shutting_down))


# ------------------------------------------------------------------ the Start menu, Windows' list


def _open(wait_s: float = 60.0) -> int:
    """A click on Magnet in the Start menu: show the page, and start Magnet if needed."""
    from magnet.cli import main as cli_main

    end, started = time.monotonic() + wait_s, False
    while True:
        err = io.StringIO()
        code = cli_main(["open"], out=io.StringIO(), err=err)
        if code == 0 or time.monotonic() >= end:
            break
        if not started:  # if it runs already, this one ends by itself
            started = True
            subprocess.Popen([sys.executable, "-m", "magnet", "run"], close_fds=True)
        time.sleep(0.5)
    if code != 0:
        _message_box(f"Magnet's page does not open.\n\n{err.getvalue().strip()}")
    return code


def _uninstall() -> int:
    """From Settings, Apps. There is no window to answer in, so a message asks."""
    from magnet import install
    from magnet.core.errors import MagnetError

    question = f"Remove Magnet?\n\nWhat it recorded stays in {install.data_dir()}"
    if not _message_box(question, ask=True):
        return 1
    said: list[str] = []
    try:
        install.uninstall(install.places(), said.append)
    except (MagnetError, OSError) as exc:
        _message_box(f"Magnet is not removed: {exc}")
        return 1
    _message_box("\n\n".join(said))
    return 0


# ------------------------------------------------------------------ telling the user


def _cannot_start(error: str) -> str:
    reason = next(iter(error.splitlines()), "")[:300]
    help_ = "Magnet tries again by itself, every 10 minutes. To see more, run: magnet status"
    if is_damage(error):
        help_ = f"The database is damaged: {GO_BACK}"
    return f"Magnet cannot start, so nothing is recorded.\n\n{reason}\n\n{help_}"


def _crashes_again(wait_s: float) -> str:
    return (
        f"Magnet stopped working {CRASHES_PER_HOUR + 1} times within an hour, so nothing is "
        f"recorded now.\n\nIt starts again by itself in {max(1, round(wait_s / 60))} minutes. "
        "To see more, run: magnet status"
    )


def _tell(text: str) -> None:
    """There may be no tray icon to say it. Does not wait for the click."""
    threading.Thread(target=_message_box, args=(text,), daemon=True).start()


def _message_box(text: str, *, ask: bool = False) -> bool:  # pragma: no cover - replaced in tests
    """With ``ask``: has the user said yes?"""
    if sys.platform != "win32":
        return False
    import ctypes

    warning, yes_or_no, to_front, yes = 0x30, 0x24, 0x10000, 6
    kind = (yes_or_no if ask else warning) | to_front
    return bool(ctypes.WinDLL("user32").MessageBoxW(None, text, "Magnet", kind) == yes)
