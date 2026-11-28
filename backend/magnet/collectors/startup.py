"""Startup catch-up (spec §5.3): what changed while the engine was not running.

Run once when the engine starts, *before* the live watcher's events are trusted:

- **First run ever** (no record of a previous run): everything already in the
  watched folders is a ``baseline`` — recorded so Magnet can follow those files
  from now on, but never attributed and never sent to the inbox. Without this the
  first start would flood the inbox with every existing file (≈ 2,900 on the dev
  machine, mostly project sources).
- **Later runs**: the folders are compared with what was recorded; differences are
  emitted with ``source="startup"`` — files that arrived (or changed, or vanished)
  while Magnet was off. They carry no live context, so they go to the inbox
  unless origin evidence alone is decisive (spec §5.3).

Downloads in progress at startup: temporary download files are fed to the
``DownloadTracker`` first, so a ``name.part`` and Firefox's empty ``name``
placeholder are recognised immediately instead of the placeholder being
recorded as an empty file.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from magnet.collectors.downloads import DownloadTracker, is_temp_name
from magnet.collectors.file_watcher import DEFAULT_SKIP_DIRS
from magnet.collectors.rescan import KnownFiles, diff, scan_tree
from magnet.core.clock import Clock
from magnet.core.logging import get_logger
from magnet.core.observations import FileEventKind, FileObservation

log = get_logger(__name__)

Emit = Callable[[FileObservation], object]


@dataclass(slots=True)
class CatchUpResult:
    first_run: bool
    baseline: int = 0
    created: int = 0
    modified: int = 0
    deleted: int = 0
    pending_downloads: int = 0


def find_temp_downloads(folder: str, skip_dirs: Iterable[str] = DEFAULT_SKIP_DIRS) -> list[str]:
    """Temporary download files under ``folder`` (the files ``scan_tree`` leaves out)."""
    skip = frozenset(s.casefold() for s in skip_dirs)
    found: list[str] = []
    for current, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if d.casefold() not in skip]
        found.extend(str(Path(current, f)) for f in files if is_temp_name(f))
    return found


def catch_up(
    roots: Sequence[str | Path],
    known: KnownFiles,
    emit: Emit,
    clock: Clock,
    *,
    last_run_ms: int | None,
    tracker: DownloadTracker | None = None,
    skip_dirs: Iterable[str] = DEFAULT_SKIP_DIRS,
) -> CatchUpResult:
    """Bring the record up to date with the disk. Emits observations; returns counts."""
    now = clock.now_ms()
    result = CatchUpResult(first_run=last_run_ms is None)
    skip = tuple(skip_dirs)
    for root in (str(r) for r in roots):
        if tracker is not None:
            for temp in find_temp_downloads(root, skip):
                tracker.process(FileObservation(now, FileEventKind.CREATED, temp, root))
                result.pending_downloads += 1
        on_disk = scan_tree(root, skip)
        if result.first_run:
            for path in sorted(on_disk):
                _send(
                    emit, FileObservation(now, FileEventKind.CREATED, path, root, source="baseline")
                )
                result.baseline += 1
            continue
        for obs in diff(root, on_disk, known.known_under(root), now, root, source="startup"):
            _send(emit, obs)
            if obs.kind is FileEventKind.CREATED:
                result.created += 1
            elif obs.kind is FileEventKind.MODIFIED:
                result.modified += 1
            else:
                result.deleted += 1
    log.info(
        "startup catch-up done",
        extra={  # note: "created" is a reserved LogRecord attribute, hence the prefixes
            "first_run": result.first_run,
            "files_baseline": result.baseline,
            "files_created": result.created,
            "files_modified": result.modified,
            "files_deleted": result.deleted,
            "pending_downloads": result.pending_downloads,
        },
    )
    return result


def _send(emit: Emit, obs: FileObservation) -> None:
    try:
        emit(obs)
    except Exception:
        log.exception("startup catch-up emit failed")
