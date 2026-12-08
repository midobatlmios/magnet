"""Background start that cannot fail silently (D19).

At login the engine runs under ``pythonw.exe``: no console, so a failed start leaves
no trace, and nothing tries again. Here a failed windowless ``magnet run`` is written
to ``<data_dir>/logs/startup.log`` and retried after a delay in a **new process** (a
half-finished import cannot be repaired inside the old one). No extra process stays
alive next to a healthy engine. In a console nothing changes: the error is shown.

Standard library only at module level: the import that fails may be any dependency.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import time
import traceback
from datetime import UTC, datetime
from pathlib import Path

ATTEMPT_ENV = "_MAGNET_START_ATTEMPT"  # not MAGNET_*: that prefix belongs to the settings
STARTUP_LOG = "startup.log"
# Then every 10 min for as long as it takes: not recording is worse than a log line.
RETRY_DELAYS_S = (10, 30, 60, 120, 300, 600)
EXIT_ALREADY_RUNNING = 4


def startup_log_path() -> Path:
    """Same rule as ``core.config`` (not imported: pydantic may be what is blocked)."""
    data_dir = os.environ.get("MAGNET_DATA_DIR")
    if data_dir:
        return Path(data_dir) / "logs" / STARTUP_LOG
    local = os.environ.get("LOCALAPPDATA")
    base = Path(local) / "Magnet" if local else Path.home() / ".magnet"
    return base / "logs" / STARTUP_LOG


def _log_failure(attempt: int, error: str, detail: str, retry_in_s: int) -> None:
    entry = {
        "ts": datetime.now(UTC).isoformat(timespec="milliseconds"),
        "level": "ERROR",
        "msg": "engine start failed",
        "attempt": attempt,
        "error": error,
        "detail": detail,
        "retry_in_s": retry_in_s,
    }
    try:
        path = startup_log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        pass  # still retry


def _respawn(attempt: int) -> None:
    subprocess.Popen(  # noqa: S603 - our own interpreter and arguments
        [sys.executable, "-m", "magnet", *sys.argv[1:]],
        env={**os.environ, ATTEMPT_ENV: str(attempt)},
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
    )


def _is_background_run() -> bool:
    windowless = sys.stdout is None or ATTEMPT_ENV in os.environ
    return windowless and "run" in sys.argv[1:]


def main() -> int:
    if not _is_background_run():
        from magnet.cli import main as cli_main

        return cli_main()

    attempt = int(os.environ.get(ATTEMPT_ENV, "1"))
    err = io.StringIO()
    try:
        from magnet.cli import main as cli_main

        code = cli_main(out=io.StringIO(), err=err)
        if code in (0, EXIT_ALREADY_RUNNING):
            return code
        error, detail = err.getvalue().strip(), ""
    except Exception as exc:
        error, detail = f"{type(exc).__name__}: {exc}", traceback.format_exc()
    delay = RETRY_DELAYS_S[min(attempt, len(RETRY_DELAYS_S)) - 1]
    _log_failure(attempt, error, detail, delay)
    time.sleep(delay)
    _respawn(attempt + 1)
    return 1
