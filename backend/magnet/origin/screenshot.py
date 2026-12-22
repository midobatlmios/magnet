"""Screenshot context (spec §5.5): which window was in front when a screenshot appeared.

A screenshot taken while a project's window is in focus is strong evidence for
that project. Two details make or break it:

1. **As of arrival, not processing.** A file is handled seconds after it appears
   (watcher hold, stability check); the user may have switched windows by then.
   ``ForegroundHistory`` keeps recent *privacy-filtered* window observations, and
   ``context_at(ts)`` answers "what was in front at that moment".
2. **Skip the tool.** With Snipping Tool, ShareX, Greenshot… the tool's own overlay
   is in front when the file is written; the useful context is the window before it.

No guessing: if the screen was locked, the machine asleep, recording paused, or an
excluded app was in front at that moment, there is no context.

What counts as a screenshot: a file in the Screenshots known folder, or a file
named the way common screenshot tools name them.
"""

from __future__ import annotations

import re
import threading
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import PureWindowsPath

from magnet.collectors.known_folders import WatchedFolder, folder_for
from magnet.core.observations import ContextEvent, WindowObservation

# Process names of screenshot tools (lower case). Their windows are skipped.
SCREENSHOT_TOOLS = frozenset(
    {
        "snippingtool.exe",
        "screenclippinghost.exe",  # Win+Shift+S overlay
        "sharex.exe",
        "greenshot.exe",
        "lightshot.exe",
        "screenpresso.exe",
        "flameshot.exe",
        "picpick.exe",
        "snagit32.exe",
        "snagiteditor.exe",
    }
)

# File names produced by common screenshot tools (Windows English/French, ShareX, …).
SCREENSHOT_NAME_PATTERNS = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"^screenshot[ _(-]",  # "Screenshot 2026-11-28 140322.png", "Screenshot (12).png"
        r"^screen shot ",
        r"^capture d.(é|e)cran",  # French Windows
        r"^bildschirmfoto",
        r"^snip[ _-]",
        r"^sharex[_ -]",
        r"^\w+_[a-z0-9]{8,}\.(png|jpg)$",  # ShareX default "Firefox_AbC12dEf34.png"
    )
)
IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"})

# Events after which nothing that was "in front" counts any more.
_BLANKING = frozenset(
    {ContextEvent.LOCK, ContextEvent.SUSPEND, ContextEvent.PAUSED, ContextEvent.ENGINE_STOP}
)
_UNBLANKING = frozenset({ContextEvent.UNLOCK, ContextEvent.RESUME, ContextEvent.UNPAUSED})
_WINDOW_EVENTS = frozenset({ContextEvent.FOREGROUND, ContextEvent.TITLE_CHANGE, ContextEvent.POLL})


def is_screenshot(path: str, folders: Iterable[WatchedFolder] = ()) -> bool:
    """In the Screenshots folder, or an image named like a screenshot tool names them."""
    p = PureWindowsPath(path)
    if p.suffix.lower() not in IMAGE_EXTENSIONS:
        return False
    home = folder_for(path, folders)
    if home is not None and home.name == "screenshots":
        return True
    # The ShareX pattern is broad; only trust it inside a folder named ShareX.
    patterns = SCREENSHOT_NAME_PATTERNS[:-1]
    if any(part.lower() == "sharex" for part in p.parts):
        patterns = SCREENSHOT_NAME_PATTERNS
    return any(rx.search(p.name) for rx in patterns)


@dataclass(frozen=True, slots=True)
class ScreenshotContext:
    window: WindowObservation  # the window in front (already privacy-filtered)
    tool: str | None  # screenshot tool that was in front, if one was skipped
    window_since_ms: int  # since when that window had been in front


class ForegroundHistory:
    """Recent window and session observations; thread-safe; bounded in time and size."""

    def __init__(self, *, keep_ms: int = 30 * 60_000, max_items: int = 5_000) -> None:
        self._keep = keep_ms
        self._items: deque[WindowObservation] = deque(maxlen=max_items)
        self._lock = threading.Lock()

    def add(self, obs: WindowObservation) -> None:
        """Feed every *stored* (privacy-filtered) context observation, in time order."""
        if obs.event not in _WINDOW_EVENTS | _BLANKING | _UNBLANKING:
            return
        with self._lock:
            self._items.append(obs)
            while self._items and self._items[-1].ts - self._items[0].ts > self._keep:
                self._items.popleft()

    def clear(self) -> None:
        with self._lock:
            self._items.clear()

    def context_at(self, ts: int) -> ScreenshotContext | None:
        """Window in front at ``ts`` (skipping screenshot tools), or None."""
        with self._lock:
            items = [o for o in self._items if o.ts <= ts]
        tool: str | None = None
        for obs in reversed(items):
            if obs.event in _BLANKING:
                return None  # locked / asleep / paused at that moment
            if obs.event in _UNBLANKING:
                continue  # the window before the lock is not "in front" any more…
            if obs.excluded:
                return None  # an excluded app was in front: no evidence, by design
            name = (obs.process_name or "").lower()
            if name in SCREENSHOT_TOOLS:
                tool = tool or obs.process_name
                continue
            return ScreenshotContext(window=obs, tool=tool, window_since_ms=obs.ts)
        return None
