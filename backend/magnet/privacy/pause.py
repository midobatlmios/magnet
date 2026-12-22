"""Pause and resume recording (spec §2.6, §8.7, §10).

The pause state lives in a tiny JSON file, ``<data_dir>/pause.json``, not in the
database, so that the CLI, the tray and the engine can all change it at any time
without the database write lock (architecture D14). Its presence means "paused":

    {"since": <utc ms>, "until": <utc ms or null>}

``until = null`` pauses until resumed; otherwise the pause ends on its own.

Fail closed: if the file exists but cannot be read or parsed, recording stays
paused (and the error is logged) — a broken pause must never silently resume.
Writes are atomic (temp file + replace), so a reader never sees half a file.
"""

from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass
from pathlib import Path

from magnet.core.clock import Clock
from magnet.core.files import when_free
from magnet.core.logging import get_logger

log = get_logger(__name__)

PAUSE_FILE_NAME = "pause.json"


@dataclass(frozen=True, slots=True)
class PauseStatus:
    paused: bool
    since: int | None = None  # UTC ms
    until: int | None = None  # UTC ms; None while paused = until resumed
    corrupt: bool = False  # file unreadable: treated as paused

    def remaining_ms(self, now_ms: int) -> int | None:
        if not self.paused or self.until is None:
            return None
        return max(0, self.until - now_ms)


class PauseControl:
    """Reads and writes the shared pause state. Cheap enough to call per observation."""

    def __init__(self, data_dir: Path, clock: Clock) -> None:
        self.path = data_dir / PAUSE_FILE_NAME
        self._clock = clock

    # ------------------------------------------------------------ writers

    def pause(self, duration_ms: int | None = None) -> PauseStatus:
        """Pause now, for ``duration_ms`` or until ``resume()``."""
        if duration_ms is not None and duration_ms <= 0:
            raise ValueError("pause duration must be positive")
        now = self._clock.now_ms()
        until = now + duration_ms if duration_ms is not None else None
        self._write({"since": now, "until": until})
        log.info("recording paused", extra={"until": until})
        return PauseStatus(paused=True, since=now, until=until)

    def resume(self) -> bool:
        """Resume recording. Returns True if it was paused."""
        was = self.status().paused
        when_free(lambda: self.path.unlink(missing_ok=True))
        if was:
            log.info("recording resumed")
        return was

    # ------------------------------------------------------------ readers

    def status(self) -> PauseStatus:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return PauseStatus(paused=False)
        except OSError:
            log.error("pause file unreadable; staying paused", exc_info=True)
            return PauseStatus(paused=True, corrupt=True)
        try:
            data = json.loads(raw)
            since = data["since"]
            until = data["until"]
            if not isinstance(since, int) or not (until is None or isinstance(until, int)):
                raise TypeError("bad field types")
        except (ValueError, KeyError, TypeError):
            log.error("pause file malformed; staying paused")
            return PauseStatus(paused=True, corrupt=True)

        if until is not None and self._clock.now_ms() >= until:
            return PauseStatus(paused=False, since=since, until=until)  # expired
        return PauseStatus(paused=True, since=since, until=until)

    def is_paused(self) -> bool:
        return self.status().paused

    # ------------------------------------------------------------ internals

    def _write(self, data: dict[str, int | None]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f"{self.path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        when_free(lambda: tmp.replace(self.path))  # atomic on the same volume
