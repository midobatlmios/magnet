"""Stability gate and de-duplication (spec §5.3 steps 3-4).

Sits after the download tracker. A new or changed file is passed on only once
it has stopped changing, so Magnet never records a half-written file.

Rules:

- **Stable** = size and modification time unchanged across ``checks`` (3)
  consecutive looks ``interval`` (1 s) apart. Looking uses ``os.stat`` only,
  which never opens the file for writing and never locks it (spec §2.4, §5.3).
- **Merge**: all events for a path that is still waiting collapse into one,
  keeping the *first* arrival time (spec §5.3 step 7).
- **Duplicates**: a ``modified`` also waits until stable; if at release the file's
  size and mtime are identical to what was last released for that path, nothing
  changed (e.g. Windows' trailing "modified" after a close) and it is dropped. A
  real change is kept however soon it comes. A repeated rename notification
  within ``dedup_ms`` (2 s) is dropped.
- **Replace-save**: a ``deleted`` is held for ``delete_hold_ms``. If the same path
  is created again in that time (Word and many editors save by writing a temp
  file, deleting the original and renaming), the pair becomes one ``modified``.
  A path created and deleted before it ever became stable leaves nothing.
- **Downloads**: while ``is_pending(path)`` is true (e.g. Firefox's empty
  placeholder next to ``name.part``) the file waits without being examined.
- **Never stuck**: a file still changing after ``max_wait_ms`` (5 min, e.g. a
  growing log) is released anyway, so it is never lost.
- **Renames** of a released file pass straight through; a rename of a file
  still waiting moves its waiting entry to the new name.

Times: events reach this stage ~2 s after they happened (the watcher's burst
hold), so windows compare *event* times with each other; only the waiting
itself uses the clock.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path, PureWindowsPath

from magnet.core.clock import Clock
from magnet.core.logging import get_logger
from magnet.core.observations import FileEventKind, FileObservation

log = get_logger(__name__)

WATCHER = "watcher"  # FileObservation.source of live change notifications

Emit = Callable[[FileObservation], object]
Stat = Callable[[str], tuple[int, int] | None]  # (size, mtime_ns) or None if missing
IsPending = Callable[[str], bool]


def os_stat(path: str) -> tuple[int, int] | None:
    """Size and mtime without opening the file for writing (no lock, no interference)."""
    try:
        st = Path(path).stat()
    except FileNotFoundError:
        return None
    return st.st_size, st.st_mtime_ns


def _key(path: str) -> str:
    return str(PureWindowsPath(path)).casefold()


@dataclass(slots=True)
class _Waiting:
    obs: FileObservation  # merged observation to release (kind, path, first arrival ts)
    since_ms: int  # clock time it started waiting
    last_stat: tuple[int, int] | None = None
    stable_count: int = 0


@dataclass(slots=True)
class _HeldDelete:
    obs: FileObservation
    since_ms: int
    was_waiting: bool  # deleted before it ever became stable (never released)


@dataclass(slots=True)
class GateStats:
    released: int = 0
    merged: int = 0  # events folded into a waiting entry
    duplicates: int = 0
    replace_saves: int = 0
    vanished: int = 0  # created then gone before becoming stable
    forced: int = 0  # released after max_wait without settling
    stat_errors: int = 0


class StabilityGate:
    """Thread-safe: ``submit`` from the watcher side, ``tick`` from a timer."""

    def __init__(
        self,
        emit: Emit,
        clock: Clock,
        *,
        stat: Stat = os_stat,
        is_pending: IsPending | None = None,
        checks: int = 3,
        interval_ms: int = 1_000,
        dedup_ms: int = 2_000,
        delete_hold_ms: int = 5_000,
        max_wait_ms: int = 5 * 60_000,
    ) -> None:
        if checks < 1:
            raise ValueError("checks must be >= 1")
        self._emit = emit
        self._clock = clock
        self._stat = stat
        self._is_pending = is_pending or (lambda _p: False)
        self._checks = checks
        self._interval = interval_ms
        self._dedup = dedup_ms
        self._delete_hold = delete_hold_ms
        self._max_wait = max_wait_ms
        self._lock = threading.Lock()
        self._waiting: dict[str, _Waiting] = {}
        self._deletes: dict[str, _HeldDelete] = {}
        # path key -> (last released observation, file stat at release)
        self._last_released: dict[str, tuple[FileObservation, tuple[int, int] | None]] = {}
        self._last_tick: int | None = None
        self.stats = GateStats()

    # ------------------------------------------------------------ input

    def submit(self, obs: FileObservation) -> None:
        with self._lock:
            ready = self._submit(obs)
        for o in ready:
            self._send(o)

    def _submit(self, obs: FileObservation) -> list[FileObservation]:
        now = self._clock.now_ms()
        kind = obs.kind

        if kind is FileEventKind.BURST:
            return [obs]

        if kind is FileEventKind.MOVED and obs.dest_path is not None:
            src, dst = _key(obs.path), _key(obs.dest_path)
            waiting = self._waiting.pop(src, None)
            if waiting is not None:  # renamed while still waiting: follow it
                self._waiting[dst] = replace(
                    waiting, obs=replace(waiting.obs, path=obs.dest_path, dest_path=None)
                )
                self.stats.merged += 1
                return []
            if self._is_duplicate_move(obs):
                return []
            self._remember(obs, None)
            return [obs]

        k = _key(obs.path)

        if kind is FileEventKind.DELETED:
            was_waiting = self._waiting.pop(k, None) is not None
            self._deletes[k] = _HeldDelete(obs, now, was_waiting)
            return []

        # created / modified
        held = self._deletes.pop(k, None)
        if held is not None:
            self.stats.replace_saves += 1
            if not held.was_waiting:
                # The file existed and was replaced in place: one change, not delete + new.
                obs = replace(obs, kind=FileEventKind.MODIFIED)
            # else: a file that was still waiting came straight back; keep it as it is.

        waiting = self._waiting.get(k)
        if waiting is not None:
            self.stats.merged += 1
            first = waiting.obs
            merged_kind = first.kind if first.kind is FileEventKind.CREATED else obs.kind
            waiting.obs = replace(
                first,
                kind=merged_kind,
                ts=min(first.ts, obs.ts),
                temp_path=first.temp_path or obs.temp_path,
                # A rescan can reach the gate before the watcher's own (held) event
                # for the same file; the file still arrived live, and live arrivals
                # get live context (screenshots) — so the watcher's source wins.
                source=WATCHER if WATCHER in (first.source, obs.source) else first.source,
            )
            waiting.stable_count, waiting.last_stat = 0, None  # it changed: start over
            return []

        self._waiting[k] = _Waiting(obs, now)
        return []

    # ------------------------------------------------------------ timer

    def tick(self) -> None:
        """Examine waiting files (at most once per interval) and release held deletes."""
        now = self._clock.now_ms()
        ready: list[FileObservation] = []
        with self._lock:
            for k, held in list(self._deletes.items()):
                if now - held.since_ms >= self._delete_hold:
                    del self._deletes[k]
                    self._last_released.pop(k, None)
                    if held.was_waiting:
                        self.stats.vanished += 1  # short-lived file: never recorded at all
                    else:
                        ready.append(held.obs)
            if self._last_tick is not None and now - self._last_tick < self._interval:
                for o in ready:
                    self._send(o)
                return
            self._last_tick = now
            for k, w in list(self._waiting.items()):
                path = w.obs.path
                if self._is_pending(path):
                    w.stable_count, w.last_stat = 0, None
                    continue
                try:
                    st = self._stat(path)
                except OSError:
                    self.stats.stat_errors += 1
                    w.stable_count, w.last_stat = 0, None
                    continue
                if st is None:
                    # Gone. A delete event normally settles it; if none ever comes
                    # (missed event), drop it after max wait instead of leaking.
                    if now - w.since_ms >= self._max_wait:
                        del self._waiting[k]
                        self.stats.vanished += 1
                    continue
                if st == w.last_stat:
                    w.stable_count += 1
                else:
                    w.last_stat, w.stable_count = st, 1
                forced = now - w.since_ms >= self._max_wait
                if w.stable_count >= self._checks or forced:
                    if forced and w.stable_count < self._checks:
                        self.stats.forced += 1
                        log.info("file released before settling (max wait reached)")
                    del self._waiting[k]
                    if self._unchanged_since_release(k, w):
                        self.stats.duplicates += 1  # an echo: same content as released
                        continue
                    self._remember(w.obs, w.last_stat)
                    ready.append(w.obs)
            self._forget_old(now)
        for o in sorted(ready, key=lambda x: x.ts):
            self._send(o)

    def flush(self) -> None:
        """On shutdown: release everything still waiting or held, as it stands."""
        with self._lock:
            ready = [w.obs for w in self._waiting.values()]
            ready += [h.obs for h in self._deletes.values() if not h.was_waiting]
            self._waiting.clear()
            self._deletes.clear()
        for o in sorted(ready, key=lambda x: x.ts):
            self._send(o)

    def waiting_paths(self) -> list[str]:
        with self._lock:
            return [w.obs.path for w in self._waiting.values()]

    def waits_since(self, ms: int) -> bool:
        """Is a file still waiting that was here at this time already?"""
        with self._lock:
            return any(w.since_ms <= ms for w in self._waiting.values())

    # ------------------------------------------------------------ internals

    def _unchanged_since_release(self, k: str, w: _Waiting) -> bool:
        # Applies to `created` too: at startup the watcher and the catch-up scan can
        # both report the same new file; the second one is an echo (M1.15).
        if w.last_stat is None:
            return False
        prev = self._last_released.get(k)
        return prev is not None and prev[1] == w.last_stat

    def _is_duplicate_move(self, obs: FileObservation) -> bool:
        prev = self._last_released.get(_key(obs.dest_path or obs.path))
        if prev is None:
            return False
        p = prev[0]
        if (
            p.kind is FileEventKind.MOVED
            and p.path == obs.path
            and p.dest_path == obs.dest_path
            and abs(obs.ts - p.ts) <= self._dedup
        ):
            self.stats.duplicates += 1
            return True
        return False

    def _remember(self, obs: FileObservation, st: tuple[int, int] | None) -> None:
        self._last_released[_key(obs.dest_path or obs.path)] = (obs, st)

    def _forget_old(self, now: int) -> None:
        """Released-event memory only serves de-duplication; drop entries well past it."""
        horizon = now - 10 * self._dedup
        for k in [k for k, (o, _st) in self._last_released.items() if o.ts < horizon]:
            del self._last_released[k]

    def _send(self, obs: FileObservation) -> None:
        try:
            self._emit(obs)
            self.stats.released += 1
        except Exception:
            log.exception("stability gate emit failed")
