"""Rescan: catch file events the watcher missed (spec §5.3 "Missed events").

The Windows change API drops events when its buffer overflows (e.g. unzipping a
large archive), bursts are deliberately collapsed (D1b), and while recording is
paused nothing is recorded live (D14). The rescanner makes all of that whole by
comparing a folder on disk with what Magnet has recorded for it:

- on disk, not recorded            → ``created``
- recorded, size or mtime differ   → ``modified``
- recorded, no longer on disk      → ``deleted``

Observations carry ``source="rescan"`` and go through the same download tracker
and stability gate as live events.

When it runs: every ``interval`` (15 min) over all watch roots; at once for a
root whose watcher reported lost events (overflow); for a subtree when a burst
there has ended. Requests are de-duplicated, and a request for a folder already
covered by a pending wider one is dropped. The worker thread runs at Windows
*background* priority (lower CPU and disk priority, spec §2.8).

An excluded folder is not entered (``PrivacyFilter``): there is nothing to record in it,
and it can hold more files than everything else together.

A file that was moved into a project folder that is not watched is still followed (M6.1),
but nobody reports what happens to it there. ``check_followed`` looks after each full
rescan whether those files are still in their place. ``find_lost`` is the other way round:
at the start and once a day it looks for the files that are marked missing (M6.2).

Not seeing a file is not the same as knowing that it is gone (M6.2): nothing is reported
for a drive that is not connected, or for a folder that Windows does not let us list.

What Magnet has recorded comes from a ``KnownFiles`` provider — the database in
the engine (M1.21), an in-memory snapshot in tests.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
from typing import Protocol

from magnet.collectors.downloads import is_temp_name
from magnet.collectors.file_watcher import DEFAULT_SKIP_DIRS, IGNORED_NAMES
from magnet.collectors.known_folders import is_within
from magnet.core.background import lower_thread_priority
from magnet.core.clock import Clock
from magnet.core.logging import get_logger
from magnet.core.observations import FileEventKind, FileObservation
from magnet.privacy.redaction import PrivacyFilter

log = get_logger(__name__)

FileState = tuple[int, int]  # (size, mtime_ns)
Emit = Callable[[FileObservation], object]

LOST_INTERVAL_MS = 24 * 3_600_000


class KnownFiles(Protocol):
    """What Magnet has recorded as present under a folder: path -> (size, mtime_ns)."""

    def known_under(self, folder: str) -> dict[str, FileState]: ...


@dataclass
class SnapshotKnownFiles:
    """In-memory ``KnownFiles`` (tests, and a cache if ever needed)."""

    files: dict[str, FileState] = field(default_factory=dict)

    def known_under(self, folder: str) -> dict[str, FileState]:
        return {p: s for p, s in self.files.items() if is_within(p, folder)}


def _key(path: str) -> str:
    return str(PureWindowsPath(path)).casefold()


def _is_connected(folder: str) -> bool:
    """False if the drive of this folder is not there, for example a USB disk."""
    try:
        return Path(Path(folder).anchor).exists()
    except OSError:
        return False


def _is_gone(path: str) -> bool:
    """False if Windows does not say: no access is not the same as no file."""
    try:
        Path(path).lstat()
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return False


def _anywhere(_folder: str) -> bool:
    return True


def scan_tree(
    folder: str,
    skip_dirs: Iterable[str] = DEFAULT_SKIP_DIRS,
    enter: Callable[[str], bool] = _anywhere,
    unreadable: list[str] | None = None,
) -> dict[str, FileState]:
    """Every regular file under ``folder``: path -> (size, mtime_ns).

    Same filters as the watcher (skip-list folders, Windows' own files) plus
    temporary download names, and only folders that ``enter`` allows. Does not follow
    symlinks or junctions. Uses ``scandir`` metadata only — no file is opened. Folders and
    files that are there but cannot be looked at are added to ``unreadable``.
    """
    unreadable = [] if unreadable is None else unreadable
    skip = frozenset(s.casefold() for s in skip_dirs)
    found: dict[str, FileState] = {}
    stack = [folder] if enter(folder) else []
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                entries = list(it)
        except (FileNotFoundError, NotADirectoryError):
            continue  # vanished
        except OSError:
            unreadable.append(current)
            continue
        for entry in entries:
            try:
                if entry.is_symlink() or entry.is_junction():
                    # Never follow links out of the watched tree. (A junction is not a
                    # "symlink" to Python, so it needs its own check — found in M1.14.)
                    # OneDrive folders are reparse points too, but not junctions: kept.
                    continue
                if entry.is_dir(follow_symlinks=False):
                    if entry.name.casefold() not in skip and enter(entry.path):
                        stack.append(entry.path)
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
                name = entry.name.casefold()
                if name in IGNORED_NAMES or is_temp_name(entry.path):
                    continue
                st = entry.stat(follow_symlinks=False)
            except FileNotFoundError:
                continue
            except OSError:
                unreadable.append(entry.path)
                continue
            found[entry.path] = (st.st_size, st.st_mtime_ns)
    return found


def _same_state(disk: FileState, known: FileState) -> bool:
    """Same size and same modified time at millisecond precision (what the DB stores).

    Comparing nanoseconds would report every recorded file as modified on every
    rescan, because the database keeps milliseconds (found wiring M1.21).
    """
    return disk[0] == known[0] and disk[1] // 1_000_000 == known[1] // 1_000_000


def diff(
    folder: str,
    on_disk: dict[str, FileState],
    known: dict[str, FileState],
    ts: int,
    root: str,
    source: str = "rescan",
) -> list[FileObservation]:
    """Observations that bring ``known`` in line with ``on_disk`` (sorted by path)."""
    disk_by_key = {_key(p): (p, s) for p, s in on_disk.items()}
    known_by_key = {_key(p): (p, s) for p, s in known.items()}
    out: list[FileObservation] = []
    for k in sorted(disk_by_key.keys() | known_by_key.keys()):
        d, kn = disk_by_key.get(k), known_by_key.get(k)
        if d is not None and kn is None:
            out.append(FileObservation(ts, FileEventKind.CREATED, d[0], root, source=source))
        elif d is None and kn is not None:
            out.append(FileObservation(ts, FileEventKind.DELETED, kn[0], root, source=source))
        elif d is not None and kn is not None and not _same_state(d[1], kn[1]):
            out.append(FileObservation(ts, FileEventKind.MODIFIED, d[0], root, source=source))
    return out


def differences(
    folder: str,
    known: KnownFiles,
    ts: int,
    root: str,
    *,
    skip_dirs: Iterable[str] = DEFAULT_SKIP_DIRS,
    privacy: PrivacyFilter | None = None,
    source: str = "rescan",
) -> list[FileObservation]:
    """What is different on the disk from what is recorded, except for what is left out."""
    if not _is_connected(folder):
        return []
    enter = _anywhere if privacy is None else privacy.folder_allowed
    unreadable: list[str] = []
    on_disk = scan_tree(folder, skip_dirs, enter, unreadable)
    found = diff(folder, on_disk, known.known_under(folder), ts, root, source)
    # What was recorded before its folder was left out is not gone, only not looked at.
    skip = frozenset(s.casefold() for s in skip_dirs)
    above = len(PureWindowsPath(folder).parts)
    return [
        o
        for o in found
        if not skip.intersection(p.casefold() for p in PureWindowsPath(o.path).parts[above:-1])
        and (privacy is None or privacy.path_allowed(o.path))
        and not (o.kind is FileEventKind.DELETED and any(is_within(o.path, u) for u in unreadable))
    ]


@dataclass(slots=True)
class RescanStats:
    scans: int = 0
    found: int = 0  # observations produced
    overflows: int = 0
    errors: int = 0
    last_error: str | None = None


class Rescanner:
    """Thread-safe request queue + worker. Call ``run_pending()`` or ``start()`` a thread."""

    def __init__(
        self,
        roots: Sequence[str | Path],
        known: KnownFiles,
        emit: Emit,
        clock: Clock,
        *,
        skip_dirs: Iterable[str] = DEFAULT_SKIP_DIRS,
        privacy: PrivacyFilter | None = None,
        interval_s: float = 15 * 60,
        followed: Callable[[], Iterable[str]] = tuple,
        lost: Callable[[], Iterable[str]] = tuple,
    ) -> None:
        self._roots = [str(r) for r in roots]
        self._known = known
        self._emit = emit
        self._clock = clock
        self._skip = tuple(skip_dirs)
        self._privacy = privacy  # asked at each scan: the user can change the exclusions
        self._interval = interval_s
        self._followed = followed  # folders of files to check on; may hold watched ones
        self._lost = lost  # where files that are marked missing are now
        self._lock = threading.Lock()
        self._pending: list[str] = []
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.stats = RescanStats()

    # ------------------------------------------------------------ requests

    def request(self, folder: str) -> None:
        """Rescan ``folder`` (a root or a subtree) soon."""
        with self._lock:
            if any(is_within(folder, p) for p in self._pending):
                return  # already covered by a pending wider (or equal) request
            self._pending = [p for p in self._pending if not is_within(p, folder)]
            self._pending.append(folder)
        self._wake.set()

    def request_all(self) -> None:
        for root in self._roots:
            self.request(root)

    def on_events_lost(self, root: str) -> None:
        """The watcher's buffer overflowed for ``root``: events are gone, rescan it now."""
        self.stats.overflows += 1
        log.warning("file events lost (buffer overflow); rescanning root")
        self.request(root)

    def pending(self) -> list[str]:
        with self._lock:
            return list(self._pending)

    # ------------------------------------------------------------ work

    def run_pending(self) -> int:
        """Scan every pending folder now. Returns the number of observations emitted."""
        with self._lock:
            todo, self._pending = self._pending, []
        emitted = 0
        for folder in todo:
            emitted += self._scan(folder)
        return emitted

    def _root_of(self, folder: str) -> str:
        """The (most specific) watch root containing ``folder``; itself if none does."""
        containing = [r for r in self._roots if is_within(folder, r)]
        return max(containing, key=len) if containing else folder

    def _scan(self, folder: str) -> int:
        try:
            found = differences(
                folder,
                self._known,
                self._clock.now_ms(),
                self._root_of(folder),
                skip_dirs=self._skip,
                privacy=self._privacy,
            )
        except Exception as exc:
            self.stats.errors += 1
            self.stats.last_error = f"{type(exc).__name__}: {exc}"
            log.exception("rescan failed")
            return 0
        self.stats.scans += 1
        self._report(found)
        return len(found)

    def _report(self, found: list[FileObservation]) -> None:
        self.stats.found += len(found)
        if found:
            log.info("rescan found missed changes", extra={"count": len(found)})
        for obs in found:
            try:
                self._emit(obs)
            except Exception as exc:
                self.stats.errors += 1
                self.stats.last_error = f"emit failed: {type(exc).__name__}: {exc}"

    def check_followed(self) -> int:
        """Report files that are gone from project folders that are not watched."""
        try:
            found = self._gone_from_followed()
        except Exception as exc:
            self.stats.errors += 1
            self.stats.last_error = f"{type(exc).__name__}: {exc}"
            log.exception("checking files outside the watched folders failed")
            return 0
        self._report(found)
        return len(found)

    def find_lost(self) -> int:
        """Report files that were marked missing and are in a followed place again."""
        ts = self._clock.now_ms()
        try:
            found = [
                FileObservation(
                    ts, FileEventKind.CREATED, path, self._root_of(path), source="reconcile"
                )
                for path in self._lost()
            ]
        except Exception as exc:
            self.stats.errors += 1
            self.stats.last_error = f"{type(exc).__name__}: {exc}"
            log.exception("looking for missing files failed")
            return 0
        self._report(found)
        return len(found)

    def _gone_from_followed(self) -> list[FileObservation]:
        ts = self._clock.now_ms()
        gone: dict[str, FileObservation] = {}
        for folder in self._followed():
            if any(is_within(folder, root) for root in self._roots):
                continue  # the rescan has looked there
            if not _is_connected(folder):
                continue
            for path in self._known.known_under(folder):
                if any(is_within(path, root) for root in self._roots):
                    continue
                if self._privacy is not None and not self._privacy.path_allowed(path):
                    continue
                if _is_gone(path):
                    gone[_key(path)] = FileObservation(
                        ts, FileEventKind.DELETED, path, folder, source="rescan"
                    )
        return list(gone.values())

    # ------------------------------------------------------------ thread

    def start(self) -> Rescanner:
        self._thread = threading.Thread(target=self._run, name="magnet-rescan", daemon=True)
        self._thread.start()
        return self

    def stop(self, timeout_s: float = 10.0) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout_s)

    @property
    def is_alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _run(self) -> None:
        lower_thread_priority()
        next_full = self._clock.now_ms() + int(self._interval * 1000)
        next_lost = self._clock.now_ms()
        while not self._stop.is_set():
            self._wake.wait(timeout=min(self._interval, 5.0))
            self._wake.clear()
            if self._stop.is_set():
                return
            full = self._clock.now_ms() >= next_full
            if full:
                self.request_all()
                next_full = self._clock.now_ms() + int(self._interval * 1000)
            self.run_pending()
            if full:
                self.check_followed()
            if self._clock.now_ms() >= next_lost:
                self.find_lost()
                next_lost = self._clock.now_ms() + LOST_INTERVAL_MS
