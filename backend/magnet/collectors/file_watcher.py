"""File watcher: filesystem events → ``FileObservation``s (spec §5.3, architecture D1).

Two layers, like the window collector:

- ``FileEventProcessor`` — pure logic, clock-driven, testable without a disk:
  filters (directories, skip-list folders, system files), stamps the arrival
  time the moment an event is received, and collapses bursts.
- ``FileWatcher`` — runs a watchdog ``Observer`` (ReadDirectoryChangesW on
  Windows) recursively over the watch roots and feeds the processor; a
  ``PeriodicThread`` flushes held events.

Burst batching (D1b): every event is held for ``window_ms`` (2 s) in a bucket for
its *subtree* — the first folder level under the watch root (e.g. ``Desktop\\
project``). If a subtree gets more than ``burst_threshold`` (50) events inside the
window — a ``git checkout``, an unzip, a build — its held and following events
are dropped; when the subtree has been quiet for a window, **one** ``burst``
observation (true event count, first event's time) is emitted and a rescan of
the subtree is requested (the rescan, M1.14, records
the final state). Otherwise held events are released in order with their
original arrival times. The 2-second hold costs latency, never accuracy.

Not handled here (later tasks): temp download names (M1.10), stability and
duplicate merging (M1.11), identity (M1.12), overflow (M1.14), pause and path
exclusions (applied by the sink, M1.21).
"""

from __future__ import annotations

import sys
import threading
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath

from magnet.core.clock import Clock
from magnet.core.logging import get_logger
from magnet.core.observations import FileEventKind, FileObservation

log = get_logger(__name__)

DEFAULT_SKIP_DIRS = frozenset(
    {
        "node_modules",
        "vendor",  # the same for PHP (Composer)
        ".git",
        ".venv",
        "venv",
        "__pycache__",
        "dist",
        "build",
        ".next",
        "target",
        "bin",
        "obj",
        ".idea",
        ".vscode",
        "test-results",  # what a Playwright run leaves: thousands of files, gone at the next run
        "playwright-report",
    }
)
# Files Windows and Explorer maintain on their own; never the user's work.
IGNORED_NAMES = frozenset({"desktop.ini", "thumbs.db"})

Emit = Callable[[FileObservation], object]
RescanRequest = Callable[[str], object]


def _parts(path: str) -> tuple[str, ...]:
    return PureWindowsPath(path).parts


def _key(path: str) -> str:
    return str(PureWindowsPath(path)).rstrip("\\").casefold()


@dataclass(slots=True)
class _Bucket:
    events: list[FileObservation] = field(default_factory=list)
    window_start: int = 0
    count_in_window: int = 0
    bursting: bool = False
    burst_count: int = 0
    burst_first_ts: int = 0
    burst_root: str = ""
    last_event: int = 0
    # While bursting: events in the last *finished* window (None until one finishes).
    prev_window_count: int | None = None


@dataclass(slots=True)
class WatcherHealth:
    received: int = 0
    skipped: int = 0
    emitted: int = 0
    bursts: int = 0
    overflows: int = 0  # Windows reported lost events (buffer overflow)
    errors: int = 0
    last_error: str | None = None


class FileEventProcessor:
    """Thread-safe. ``handle_*`` are called by the observer thread, ``flush`` by a timer."""

    def __init__(
        self,
        roots: Sequence[str | Path],
        emit: Emit,
        clock: Clock,
        *,
        skip_dirs: Iterable[str] = DEFAULT_SKIP_DIRS,
        burst_threshold: int = 50,
        burst_end_threshold: int | None = None,
        window_ms: int = 2_000,
        request_rescan: RescanRequest | None = None,
    ) -> None:
        self._roots = sorted((str(r) for r in roots), key=len, reverse=True)
        self._emit = emit
        self._clock = clock
        self._skip = frozenset(s.casefold() for s in skip_dirs)
        self._threshold = burst_threshold
        # A burst ends when a whole window is back to ordinary activity, not only on
        # complete silence: otherwise steady saving next to the burst (2-3 events a
        # second) kept it alive for ever and every file waited for a rescan, losing
        # its live arrival context (found by the M1.24 footprint run).
        self._end_threshold = (
            burst_end_threshold if burst_end_threshold is not None else burst_threshold // 5
        )
        self._window = window_ms
        self._request_rescan = request_rescan
        self._lock = threading.Lock()
        self._buckets: dict[str, _Bucket] = {}
        self.health = WatcherHealth()

    # ------------------------------------------------------------ classification

    def root_of(self, path: str) -> str | None:
        k = _key(path)
        for root in self._roots:
            rk = _key(root)
            if k == rk or k.startswith(rk + "\\"):
                return root
        return None

    def subtree_of(self, path: str, root: str) -> str:
        """First folder level below the root, or the root for files directly in it."""
        rel = _parts(path)[len(_parts(root)) :]
        if len(rel) <= 1:
            return root
        return str(PureWindowsPath(root, rel[0]))

    def is_skipped(self, path: str, root: str) -> bool:
        rel = _parts(path)[len(_parts(root)) :]
        if not rel:
            return True  # the root itself
        if rel[-1].casefold() in IGNORED_NAMES:
            return True
        return any(part.casefold() in self._skip for part in rel[:-1]) or (
            rel[-1].casefold() in self._skip  # an event *on* a skipped folder
        )

    # ------------------------------------------------------------ input

    def handle(
        self,
        kind: FileEventKind,
        path: str,
        dest_path: str | None = None,
        *,
        is_directory: bool = False,
    ) -> None:
        """One raw event. Arrival time is taken *now*, before anything else."""
        now = self._clock.now_ms()
        self.health.received += 1
        if is_directory:
            self.health.skipped += 1
            return
        if kind is FileEventKind.MOVED and dest_path is not None:
            src_root, dst_root = self.root_of(path), self.root_of(dest_path)
            if dst_root is None or self.is_skipped(dest_path, dst_root):
                # Moved out of what we watch (or into a skipped folder): it left.
                if src_root is not None and not self.is_skipped(path, src_root):
                    self._accept(FileObservation(now, FileEventKind.DELETED, path, src_root))
                else:
                    self.health.skipped += 1
                return
            if src_root is None or self.is_skipped(path, src_root):
                # Moved in from outside (or out of a skipped folder): it arrived.
                self._accept(FileObservation(now, FileEventKind.CREATED, dest_path, dst_root))
                return
            self._accept(FileObservation(now, kind, path, dst_root, dest_path=dest_path))
            return
        root = self.root_of(path)
        if root is None or self.is_skipped(path, root):
            self.health.skipped += 1
            return
        self._accept(FileObservation(now, kind, path, root))

    def _accept(self, obs: FileObservation) -> None:
        subject = obs.dest_path or obs.path
        subtree = self.subtree_of(subject, obs.root)
        with self._lock:
            b = self._buckets.setdefault(subtree, _Bucket(window_start=obs.ts))
            b.last_event = obs.ts
            if b.bursting:
                if obs.ts - b.window_start >= self._window:
                    b.prev_window_count = b.count_in_window
                    b.window_start, b.count_in_window = obs.ts, 0
                b.count_in_window += 1
                b.burst_count += 1
                return
            if obs.ts - b.window_start >= self._window:
                b.window_start, b.count_in_window = obs.ts, 0
            b.count_in_window += 1
            b.events.append(obs)
            if b.count_in_window > self._threshold:
                # Burst: drop what is held; one observation goes out when it ends.
                b.bursting = True
                b.burst_count = len(b.events)
                b.burst_first_ts = b.events[0].ts
                b.burst_root = obs.root
                b.events.clear()
                self.health.bursts += 1

    # ------------------------------------------------------------ output

    def flush(self) -> None:
        """Release events held longer than the window; end bursts that went quiet."""
        now = self._clock.now_ms()
        ready: list[FileObservation] = []
        rescans: list[str] = []
        with self._lock:
            for subtree, b in list(self._buckets.items()):
                if b.bursting:
                    window_done = now - b.window_start >= self._window
                    calmed = (window_done and b.count_in_window <= self._end_threshold) or (
                        b.prev_window_count is not None
                        and b.prev_window_count <= self._end_threshold
                    )
                    if now - b.last_event >= self._window or calmed:
                        ready.append(self._burst_obs(subtree, b))
                        rescans.append(subtree)
                        log.info("file burst ended", extra={"events": b.burst_count})
                        del self._buckets[subtree]
                    continue
                while b.events and now - b.events[0].ts >= self._window:
                    ready.append(b.events.pop(0))
                if not b.events and now - b.last_event >= self._window:
                    del self._buckets[subtree]
            ready.sort(key=lambda o: o.ts)
            for obs in ready:
                self._send(obs)
        for subtree in rescans:
            self._rescan(subtree)

    def flush_all(self) -> None:
        """Release everything held now, with original arrival times (shutdown).

        Subtrees still bursting request their rescan, so nothing is lost.
        """
        held: list[FileObservation] = []
        rescans: list[str] = []
        with self._lock:
            for subtree, b in self._buckets.items():
                if b.bursting:
                    held.append(self._burst_obs(subtree, b))
                    rescans.append(subtree)
                held.extend(b.events)
            self._buckets.clear()
            for obs in sorted(held, key=lambda o: o.ts):
                self._send(obs)
        for subtree in rescans:
            self._rescan(subtree)

    @staticmethod
    def _burst_obs(subtree: str, b: _Bucket) -> FileObservation:
        return FileObservation(
            b.burst_first_ts, FileEventKind.BURST, subtree, b.burst_root, count=b.burst_count
        )

    def _rescan(self, subtree: str) -> None:
        if self._request_rescan is None:
            return
        try:
            self._request_rescan(subtree)
        except Exception as exc:
            self._note_error(f"rescan request failed: {type(exc).__name__}")

    def _send(self, obs: FileObservation) -> None:
        try:
            self._emit(obs)
            self.health.emitted += 1
        except Exception as exc:
            self._note_error(f"emit failed: {type(exc).__name__}: {exc}")

    def _note_error(self, message: str) -> None:
        self.health.errors += 1
        self.health.last_error = message
        log.warning("file watcher error", extra={"error": message})


# ------------------------------------------------------------------ real watcher


def _notify_filter() -> dict[str, int]:
    """Only name, size, write-time and creation changes (Windows).

    watchdog's default also reports last-access, attribute and security changes.
    With NTFS last-access updates on (this PC), Magnet's own reads of a file (head,
    Zone.Identifier, EXIF) were reported as edits: at the first real start they
    caused bursts and rescans that recorded 1,356 baseline files twice (M1.25).
    """
    if sys.platform != "win32":  # pragma: no cover
        return {}
    from watchdog.observers import winapi as w

    return {
        "notify_filter": w.FILE_NOTIFY_CHANGE_FILE_NAME
        | w.FILE_NOTIFY_CHANGE_DIR_NAME
        | w.FILE_NOTIFY_CHANGE_SIZE
        | w.FILE_NOTIFY_CHANGE_LAST_WRITE
        | w.FILE_NOTIFY_CHANGE_CREATION
    }


_KINDS = {
    "created": FileEventKind.CREATED,
    "modified": FileEventKind.MODIFIED,
    "deleted": FileEventKind.DELETED,
    "moved": FileEventKind.MOVED,
}


class FileWatcher:
    """Watches the roots recursively with watchdog and feeds a ``FileEventProcessor``."""

    def __init__(
        self,
        processor: FileEventProcessor,
        roots: Sequence[str | Path],
        *,
        flush_interval_s: float = 0.5,
        observer_timeout_s: float = 0.2,
        on_events_lost: Callable[[str], object] | None = None,
    ) -> None:
        from watchdog.events import FileSystemEvent, FileSystemEventHandler
        from watchdog.observers import Observer

        from magnet.collectors.periodic import PeriodicThread

        proc = processor
        lost = on_events_lost

        class _Handler(FileSystemEventHandler):
            def on_any_event(self, event: FileSystemEvent) -> None:
                if event.event_type == "events_lost":
                    # Windows' change buffer overflowed: events for this root are gone.
                    proc.health.overflows += 1
                    if lost is not None:
                        try:
                            lost(_as_str(event.src_path))
                        except Exception as exc:
                            proc._note_error(f"events-lost handler failed: {type(exc).__name__}")
                    return
                kind = _KINDS.get(event.event_type)
                if kind is None:
                    return  # opened / closed: not changes
                try:
                    dest = getattr(event, "dest_path", "") or None
                    proc.handle(
                        kind,
                        _as_str(event.src_path),
                        _as_str(dest) if dest else None,
                        is_directory=event.is_directory,
                    )
                except Exception as exc:  # never kill the observer thread
                    proc._note_error(f"handle failed: {type(exc).__name__}: {exc}")

        self.processor = processor
        self._roots = [Path(r) for r in roots]
        # watchdog's Windows reader batches events for ``timeout`` before delivering
        # them; its 1 s default delays every arrival time by up to a second (M1.10).
        self._observer = Observer(timeout=observer_timeout_s, **_notify_filter())
        self._observer.name = "magnet-file-watcher"
        self._observer.daemon = True
        handler = _Handler()
        self.handler = handler  # exposed so tests can deliver synthetic events
        for root in self._roots:
            self._observer.schedule(handler, str(root), recursive=True)
        self._flusher = PeriodicThread(processor.flush, flush_interval_s, name="magnet-file-flush")

    @property
    def is_alive(self) -> bool:
        return bool(self._observer.is_alive())

    def start(self) -> FileWatcher:
        self._observer.start()
        self._flusher.start()
        log.info("file watcher started", extra={"roots": len(self._roots)})
        return self

    def stop(self, timeout_s: float = 5.0) -> None:
        self._observer.stop()
        self._observer.join(timeout_s)
        self._flusher.stop()
        self.processor.flush_all()
        log.info("file watcher stopped")


def _as_str(path: str | bytes) -> str:
    return path.decode() if isinstance(path, bytes) else path
