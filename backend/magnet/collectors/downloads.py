"""Pending downloads (spec §5.3 step 2).

Browsers write a download under a temporary name and rename it when it
completes. The temporary file must never become a user-visible record, and the
final file must keep the time the download *started* — attribution uses context
as of that moment (spec §5.3 step 7: a 5-minute download can finish after the
user has switched projects).

``DownloadTracker.process`` sits after the ``FileEventProcessor`` and rewrites
the observation stream:

- created/modified on a temp name → remembered as pending, nothing passed on;
- temp renamed to another temp name (Chromium: ``Unconfirmed 123.crdownload`` →
  ``report.pdf.crdownload``) → still the same pending download;
- temp renamed to a final name → **one** ``created`` for the final path, stamped
  with the download's start time and carrying ``temp_path``;
- temp deleted → cancelled download, nothing passed on;
- a temp with no activity for ``abandon_after_ms`` is dropped by ``expire()``.

Firefox also creates an empty placeholder with the *final* name next to
``name.part`` and overwrites it on completion. ``is_pending(path)`` is True for
such a placeholder, so the next pipeline stage (stability, M1.11) holds it
instead of recording an empty file; the completion rename then delivers it.
Events for a placeholder are swallowed while its download is pending.
"""

from __future__ import annotations

import threading
from collections.abc import Iterable
from dataclasses import dataclass, replace
from pathlib import PureWindowsPath

from magnet.core.logging import get_logger
from magnet.core.observations import FileEventKind, FileObservation

log = get_logger(__name__)

TEMP_SUFFIXES = frozenset(
    # .fdmdownload: Free Download Manager
    {".crdownload", ".part", ".tmp", ".partial", ".download", ".fdmdownload"}
)


def _key(path: str) -> str:
    return str(PureWindowsPath(path)).casefold()


def is_temp_name(path: str) -> bool:
    return PureWindowsPath(path).suffix.casefold() in TEMP_SUFFIXES


def final_name_for(temp_path: str) -> str | None:
    """``report.pdf.part`` → ``report.pdf``; None if stripping leaves no real name.

    Chromium's ``Unconfirmed 123.crdownload`` has no final name yet (returns the
    bare stem, which is not a placeholder anyone creates, so it is harmless).
    """
    p = PureWindowsPath(temp_path)
    if p.suffix.casefold() not in TEMP_SUFFIXES or not p.stem:
        return None
    return str(p.with_name(p.stem))


@dataclass(slots=True)
class PendingDownload:
    temp_path: str
    started_ts: int  # first event for the temp file: the arrival time
    last_activity_ts: int
    root: str


@dataclass(slots=True)
class DownloadStats:
    completed: int = 0
    cancelled: int = 0
    abandoned: int = 0


class DownloadTracker:
    """Thread-safe."""

    def __init__(self, *, abandon_after_ms: int = 30 * 60_000) -> None:
        self._abandon_after = abandon_after_ms
        self._lock = threading.Lock()
        self._pending: dict[str, PendingDownload] = {}  # temp path key -> download
        self.stats = DownloadStats()

    # ------------------------------------------------------------ queries

    def is_pending(self, path: str) -> bool:
        """True for a pending temp file, or a final-name placeholder of one."""
        with self._lock:
            return _key(path) in self._pending or self._is_placeholder(path)

    def pending(self) -> list[PendingDownload]:
        with self._lock:
            return list(self._pending.values())

    # ------------------------------------------------------------ stream

    def process(self, obs: FileObservation) -> list[FileObservation]:
        """Rewrite one observation into zero or more observations for the next stage."""
        with self._lock:
            return self._process(obs)

    def process_all(self, items: Iterable[FileObservation]) -> list[FileObservation]:
        out: list[FileObservation] = []
        for obs in items:
            out.extend(self.process(obs))
        return out

    def _process(self, obs: FileObservation) -> list[FileObservation]:
        kind = obs.kind
        if kind is FileEventKind.BURST:
            return [obs]

        if kind is FileEventKind.MOVED and obs.dest_path is not None:
            src_temp, dst_temp = is_temp_name(obs.path), is_temp_name(obs.dest_path)
            if src_temp and dst_temp:  # temp → temp: same download, new name
                d = self._pending.pop(_key(obs.path), None) or PendingDownload(
                    obs.dest_path, obs.ts, obs.ts, obs.root
                )
                d.temp_path, d.last_activity_ts = obs.dest_path, obs.ts
                self._pending[_key(obs.dest_path)] = d
                return []
            if src_temp:  # temp → final: the download completed
                done = self._pending.pop(_key(obs.path), None)
                self.stats.completed += 1
                started = done.started_ts if done is not None else obs.ts
                log.info("download completed")
                return [
                    FileObservation(
                        started,
                        FileEventKind.CREATED,
                        obs.dest_path,
                        obs.root,
                        temp_path=obs.path,
                    )
                ]
            if dst_temp:  # a real file renamed to a temp name: it left (as far as we care)
                return [replace(obs, kind=FileEventKind.DELETED, dest_path=None)]
            return [obs]

        if is_temp_name(obs.path):
            k = _key(obs.path)
            if kind is FileEventKind.DELETED:
                if self._pending.pop(k, None) is not None:
                    self.stats.cancelled += 1
                    log.info("download cancelled")
                return []
            existing = self._pending.get(k)
            if existing is None:
                self._pending[k] = PendingDownload(obs.path, obs.ts, obs.ts, obs.root)
            else:
                existing.last_activity_ts = obs.ts
            return []

        # A final-name placeholder of a pending download (Firefox): swallow every event
        # for it — including its deletion when Firefox replaces it — until completion.
        if self._is_placeholder(obs.path):
            return []
        return [obs]

    def _is_placeholder(self, path: str) -> bool:
        k = _key(path)
        return any(
            (final := final_name_for(d.temp_path)) is not None and _key(final) == k
            for d in self._pending.values()
        )

    # ------------------------------------------------------------ housekeeping

    def expire(self, now_ms: int) -> list[PendingDownload]:
        """Drop downloads with no activity for ``abandon_after_ms``; returns them."""
        with self._lock:
            stale = [
                d
                for d in self._pending.values()
                if now_ms - d.last_activity_ts >= self._abandon_after
            ]
            for d in stale:
                del self._pending[_key(d.temp_path)]
                self.stats.abandoned += 1
        if stale:
            log.info("downloads abandoned", extra={"count": len(stale)})
        return stale
