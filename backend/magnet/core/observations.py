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


class OriginSource(StrEnum):
    """Where a file-origin fact was read (spec §5.5)."""

    ZONE_IDENTIFIER = "zone_identifier"
    BROWSER_HISTORY = "browser_history"
    RECENT_ITEMS = "recent_items"
    SCREENSHOT = "screenshot"


class AliasKind(StrEnum):
    """What a project alias is (spec §9)."""

    NAME = "name"
    ABBREVIATION = "abbreviation"
    DOMAIN = "domain"
    REMOTE_URL = "remote_url"
    TOKEN = "token"  # noqa: S105 - a word found in titles or file names, not a secret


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


class FileEventKind(StrEnum):
    """What the file watcher saw (spec §5.3)."""

    CREATED = "created"
    MODIFIED = "modified"
    DELETED = "deleted"
    MOVED = "moved"  # rename or move within watched folders
    BURST = "burst"  # many events in one subtree, collapsed (architecture D1b)


@dataclass(frozen=True, slots=True)
class FileObservation:
    """One filesystem event, stamped the moment it was received (its arrival time)."""

    ts: int  # UTC milliseconds
    kind: FileEventKind
    path: str  # for MOVED: the old path; for BURST: the subtree folder
    root: str  # the watched folder this came from
    dest_path: str | None = None  # MOVED only
    count: int = 1  # BURST only: events collapsed into this one
    # Set when the file arrived through a temporary download name (M1.10); ``ts`` is
    # then the moment the *temporary* file first appeared — the download start.
    temp_path: str | None = None
    # Who noticed it: "watcher" (live event), "rescan" (found by comparing a folder
    # with what was recorded, M1.14) or "startup" (catch-up at start, M1.15). Rescan
    # and startup finds have no live context at arrival.
    source: str = "watcher"
