"""Observation data shared by collectors, privacy, storage and attribution.

Plain immutable dataclasses with no Windows or database dependencies, so the
pure attribution engine and the replay harness can use them too.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import StrEnum


class ContextEvent(StrEnum):
    """What a context observation records (spec §4.4, §5.2)."""

    FOREGROUND = "foreground"  # foreground window changed
    TITLE_CHANGE = "title_change"  # foreground window's title changed
    POLL = "poll"  # 5-second safety-net sample
    IDLE_START = "idle_start"
    IDLE_END = "idle_end"
    LOCK = "lock"
    UNLOCK = "unlock"
    SUSPEND = "suspend"
    RESUME = "resume"
    PAUSED = "paused"  # user paused recording
    UNPAUSED = "unpaused"
    ENGINE_START = "engine_start"
    ENGINE_STOP = "engine_stop"


@dataclass(frozen=True, slots=True)
class WindowObservation:
    """One context fact as a collector saw it — before privacy filtering."""

    ts: int  # UTC milliseconds
    event: ContextEvent
    process_name: str | None = None
    exe_path: str | None = None
    pid: int | None = None
    hwnd: int | None = None
    window_title: str | None = None
    idle: bool = False
    excluded: bool = False

    def stripped(self) -> WindowObservation:
        """Only the timestamp, event and idle flag survive; marked excluded (spec §5.2)."""
        return replace(
            self,
            process_name=None,
            exe_path=None,
            pid=None,
            hwnd=None,
            window_title=None,
            excluded=True,
        )
