"""Activity sessions from the context log (spec §4.5, §9; architecture D30).

A session is a continuous period of work. It is open while nothing blocks it and ends
when the first block appears:

- ``idle_start`` → ``idle`` (stamped at the last input, so the session ends there);
- ``lock`` → ``lock``; ``suspend`` → ``sleep``; ``paused`` → ``pause``;
- ``engine_stop`` → ``stop``; an ``engine_start`` while a session is still open means
  the engine ended without a stop marker: that session ends at its last record (``stop``).
  An ``idle_start`` dated before the start of its own run counts from that start: the
  user was idle all along, and it must not reach into the run before.

The matching ``idle_end`` / ``unlock`` / ``resume`` / ``unpaused`` / ``engine_start``
lifts the block; when none is left a new session starts at that moment. ``switch`` (the
spec's fourth reason) is not produced yet (D30).

Projects (``session_projects``) come from a resolver that turns one window into a
project and a confidence. Each window counts from its record until the next window record
or the end of the session, so the window in front when a session starts (for example the
one left in front before a lock) counts from the start. Excluded windows count as time
with no project. The real resolver is M3.6; until then no window resolves.

Sessions are derived data. ``refresh()`` keeps the sessions that ended long enough ago
to be final (``settle_ms``) and rebuilds the rest from the context log; ``full=True``
rebuilds everything; ``refresh_with_registry`` does that by itself when the registry or
the window rules changed.
"""

from __future__ import annotations

import hashlib
import json
from bisect import bisect_left
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field, replace

from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.orm import Session

from magnet.attribution import Project
from magnet.attribution.windows import WindowResolver, single_project
from magnet.core.clock import Clock
from magnet.core.logging import get_logger
from magnet.core.observations import ContextEvent, WindowObservation
from magnet.database.models import (
    ActivitySessionRow,
    ContextLogRow,
    SessionEndReason,
    SessionProjectRow,
    SettingRow,
)
from magnet.database.write_queue import WriteQueue

log = get_logger(__name__)

# Five minutes: sessions are for history and the UI, not for attribution's live evidence.
SESSIONS_INTERVAL_S = 300.0
# idle_start is written once the idle threshold has passed, stamped at the last input.
SETTLE_MARGIN_MS = 5 * 60_000

_WINDOW_EVENTS = frozenset({ContextEvent.FOREGROUND, ContextEvent.TITLE_CHANGE, ContextEvent.POLL})
_BLOCKS: dict[ContextEvent, SessionEndReason] = {
    ContextEvent.IDLE_START: SessionEndReason.IDLE,
    ContextEvent.LOCK: SessionEndReason.LOCK,
    ContextEvent.SUSPEND: SessionEndReason.SLEEP,
    ContextEvent.PAUSED: SessionEndReason.PAUSE,
    ContextEvent.ENGINE_STOP: SessionEndReason.STOP,
}
_LIFTS: dict[ContextEvent, SessionEndReason] = {
    ContextEvent.IDLE_END: SessionEndReason.IDLE,
    ContextEvent.UNLOCK: SessionEndReason.LOCK,
    ContextEvent.RESUME: SessionEndReason.SLEEP,
    ContextEvent.UNPAUSED: SessionEndReason.PAUSE,
}


@dataclass(frozen=True, slots=True)
class Resolution:
    project_id: int
    confidence: float  # (0, 1]


Resolver = Callable[[WindowObservation], Resolution | None]


def no_projects(_window: WindowObservation) -> Resolution | None:
    """No window resolves to a project."""
    return None


def resolver_for(projects: tuple[Project, ...]) -> Resolver:
    """Windows → projects with the M3.6 rules; a window two projects match equally
    counts for neither."""
    windows = WindowResolver(projects)

    def resolve(window: WindowObservation) -> Resolution | None:
        m = single_project(windows.resolve(window))
        return None if m is None else Resolution(m.project_id, m.strength)

    return resolve


RESOLVED_WITH_KEY = "sessions.resolved_with"
# Raise it when the same log gives other sessions: the stored ones are then rebuilt.
DERIVATION_VERSION = 2


def registry_fingerprint(projects: tuple[Project, ...]) -> str:
    """Changes when the rules or anything they read in the registry change."""
    key = (DERIVATION_VERSION, WindowResolver.version, projects)
    return hashlib.sha256(repr(key).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class ProjectShare:
    project_id: int
    share: float  # of the session's time
    confidence: float  # time-weighted mean of the window resolutions


@dataclass(frozen=True, slots=True)
class DerivedSession:
    started_at: int
    ended_at: int | None
    end_reason: SessionEndReason | None
    projects: tuple[ProjectShare, ...] = ()


@dataclass(frozen=True, slots=True)
class StartState:
    """Where derivation picks up: the end of the last session kept."""

    ts: int
    blocks: frozenset[SessionEndReason]
    window: WindowObservation | None = None


@dataclass(slots=True)
class _Open:
    started_at: int
    seg_start: int
    time: dict[int, int] = field(default_factory=dict)  # project → ms
    weighted: dict[int, float] = field(default_factory=dict)  # project → ms * confidence


class _Deriver:
    def __init__(self, resolver: Resolver, start: StartState | None) -> None:
        self._resolve = resolver
        self._cache: dict[tuple[object, ...], Resolution | None] = {}
        self.blocks: set[SessionEndReason] = set(start.blocks) if start else set()
        self.window: WindowObservation | None = start.window if start else None
        self.open: _Open | None = None
        self.last_ts: int | None = None
        self.done: list[DerivedSession] = []

    def feed(self, r: WindowObservation) -> None:
        ev = r.event
        if ev is ContextEvent.ENGINE_START:
            if self.open is not None and self.last_ts is not None:  # no stop marker
                self._close(self.open, self.last_ts, SessionEndReason.STOP)
            self.blocks.clear()
            self.window = None
        elif ev in _WINDOW_EVENTS:
            self._advance(r.ts)
            self.window = r
        elif ev in _BLOCKS:
            self.blocks.add(_BLOCKS[ev])
            if self.open is not None:
                self._close(self.open, r.ts, _BLOCKS[ev])
        elif ev in _LIFTS:
            self.blocks.discard(_LIFTS[ev])
        if not self.blocks and self.open is None:
            self.open = _Open(started_at=r.ts, seg_start=r.ts)
        self.last_ts = r.ts

    def finish(self, now_ms: int) -> list[DerivedSession]:
        if self.open is not None:
            end = max(now_ms, self.last_ts or now_ms)
            self._advance(end)
            self.done.append(
                DerivedSession(self.open.started_at, None, None, self._shares(self.open, end))
            )
            self.open = None
        return self.done

    def _advance(self, ts: int) -> None:
        """Count the window in front from the segment start to ``ts``."""
        o = self.open
        if o is None:
            return
        span = ts - o.seg_start
        if span > 0 and self.window is not None and not self.window.excluded:
            res = self._resolution(self.window)
            if res is not None:
                o.time[res.project_id] = o.time.get(res.project_id, 0) + span
                o.weighted[res.project_id] = (
                    o.weighted.get(res.project_id, 0.0) + span * res.confidence
                )
        o.seg_start = max(o.seg_start, ts)

    def _close(self, o: _Open, ts: int, reason: SessionEndReason) -> None:
        self._advance(ts)
        if ts > o.started_at:  # nothing happened in a session of no length
            self.done.append(DerivedSession(o.started_at, ts, reason, self._shares(o, ts)))
        self.open = None

    def _resolution(self, w: WindowObservation) -> Resolution | None:
        key = (w.process_name, w.exe_path, w.window_title)
        if key not in self._cache:
            res = self._resolve(w)
            if res is not None and not 0 < res.confidence <= 1:
                raise ValueError(f"confidence out of range: {res.confidence}")
            self._cache[key] = res
        return self._cache[key]

    @staticmethod
    def _shares(o: _Open, end: int) -> tuple[ProjectShare, ...]:
        length = end - o.started_at
        if length <= 0:
            return ()
        return tuple(
            ProjectShare(pid, min(1.0, ms / length), o.weighted[pid] / ms)
            for pid, ms in sorted(o.time.items(), key=lambda kv: (-kv[1], kv[0]))
            if ms > 0
        )


def derive_sessions(
    records: Iterable[WindowObservation],
    *,
    now_ms: int,
    resolver: Resolver = no_projects,
    start: StartState | None = None,
) -> list[DerivedSession]:
    """Sessions in ``records`` (in the order of ``_records``). Pure.

    An open session at the end is returned with ``ended_at=None``; its project shares
    count until ``now_ms``.
    """
    d = _Deriver(resolver, start)
    for r in records:
        d.feed(r)
    return d.finish(now_ms)


# ------------------------------------------------------------------ storage


@dataclass(frozen=True, slots=True)
class RefreshResult:
    kept: int  # final sessions left untouched
    removed: int  # rows deleted to be rebuilt
    written: int
    open: bool  # a session is open now


def _observation(r: ContextLogRow) -> WindowObservation:
    return WindowObservation(
        ts=r.ts,
        event=r.event,
        process_name=r.process_name,
        exe_path=r.exe_path,
        pid=r.pid,
        hwnd=r.hwnd,
        window_title=r.window_title,
        idle=r.idle,
        excluded=r.excluded,
    )


def _records(session: Session, since: int | None) -> Iterator[WindowObservation]:
    """Records from ``since`` on, by time, then by id.

    An ``idle_start`` is dated at the last input, which can be before the engine started.
    It then comes right behind its own ``engine_start`` (the last one with a lower id),
    at that time.
    """
    starts = select(ContextLogRow.id, ContextLogRow.ts).where(
        ContextLogRow.event == ContextEvent.ENGINE_START
    )
    q = select(ContextLogRow).order_by(ContextLogRow.ts, ContextLogRow.id)
    if since is not None:
        starts = starts.where(ContextLogRow.ts >= since)
    runs = session.execute(starts.order_by(ContextLogRow.id)).all()
    if since is not None:
        wanted = ContextLogRow.ts >= since
        if runs:
            idle_later = and_(
                ContextLogRow.id > runs[0][0], ContextLogRow.event == ContextEvent.IDLE_START
            )
            wanted = or_(wanted, idle_later)
        q = q.where(wanted)
    start_ids = [i for i, _ in runs]
    held: dict[int, list[WindowObservation]] = {}  # engine_start id → its early idle_starts
    for row in session.scalars(q.execution_options(yield_per=2_000)):
        if row.event is ContextEvent.IDLE_START and (n := bisect_left(start_ids, row.id)):
            start_id, start_ts = runs[n - 1]
            if row.ts < start_ts:
                held.setdefault(start_id, []).append(replace(_observation(row), ts=start_ts))
                continue
        yield _observation(row)
        if row.event is ContextEvent.ENGINE_START:
            yield from held.pop(row.id, ())


def _start_state(session: Session, prev: ActivitySessionRow) -> StartState:
    if prev.ended_at is None or prev.end_reason is None:
        raise ValueError("only a closed session can be the starting point")
    blocks = frozenset() if prev.end_reason is SessionEndReason.SWITCH else {prev.end_reason}
    # The window in front when the last kept session ended, unless the engine restarted.
    last = session.scalars(
        select(ContextLogRow)
        .where(
            ContextLogRow.ts <= prev.ended_at,
            ContextLogRow.event.in_([*_WINDOW_EVENTS, ContextEvent.ENGINE_START]),
        )
        .order_by(ContextLogRow.ts.desc(), ContextLogRow.id.desc())
        .limit(1)
    ).first()
    window = None
    if last is not None and last.event is not ContextEvent.ENGINE_START:
        window = _observation(last)
    return StartState(prev.ended_at, frozenset(blocks), window)


def refresh(
    session: Session,
    now_ms: int,
    *,
    settle_ms: int,
    resolver: Resolver = no_projects,
    full: bool = False,
) -> RefreshResult:
    """Bring ``activity_sessions`` up to date with the context log. Call in a write
    transaction (the writer queue). Sessions that ended before ``now_ms - settle_ms``
    are final and kept, unless ``full``."""
    total = session.scalar(select(func.count()).select_from(ActivitySessionRow)) or 0
    anchor: ActivitySessionRow | None = None
    if not full:
        anchor = session.scalars(
            select(ActivitySessionRow)
            .where(
                or_(
                    ActivitySessionRow.ended_at.is_(None),
                    ActivitySessionRow.ended_at >= now_ms - settle_ms,
                )
            )
            .order_by(ActivitySessionRow.started_at, ActivitySessionRow.id)
            .limit(1)
        ).first()
    prev: ActivitySessionRow | None = None
    if not full:
        q = select(ActivitySessionRow)
        if anchor is not None:
            q = q.where(ActivitySessionRow.started_at < anchor.started_at)
        prev = session.scalars(
            q.order_by(ActivitySessionRow.started_at.desc(), ActivitySessionRow.id.desc()).limit(1)
        ).first()

    if full:
        doomed = select(ActivitySessionRow.id)
    elif anchor is not None:
        doomed = select(ActivitySessionRow.id).where(
            ActivitySessionRow.started_at >= anchor.started_at
        )
    else:
        doomed = None
    removed = 0
    if doomed is not None:
        session.execute(delete(SessionProjectRow).where(SessionProjectRow.session_id.in_(doomed)))
        removed = int(
            session.execute(
                delete(ActivitySessionRow).where(ActivitySessionRow.id.in_(doomed))
            ).rowcount  # type: ignore[attr-defined]
        )

    start = _start_state(session, prev) if prev is not None else None
    derived = derive_sessions(
        _records(session, start.ts if start else None),
        now_ms=now_ms,
        resolver=resolver,
        start=start,
    )
    for d in derived:
        row = ActivitySessionRow(
            started_at=d.started_at, ended_at=d.ended_at, end_reason=d.end_reason
        )
        session.add(row)
        session.flush()
        session.add_all(
            SessionProjectRow(
                session_id=row.id, project_id=p.project_id, share=p.share, confidence=p.confidence
            )
            for p in d.projects
        )
    session.flush()
    return RefreshResult(
        kept=total - removed,
        removed=removed,
        written=len(derived),
        open=bool(derived) and derived[-1].ended_at is None,
    )


def refresh_with_registry(
    session: Session, now_ms: int, projects: tuple[Project, ...], *, settle_ms: int
) -> RefreshResult:
    """``refresh`` with the current registry; everything is rebuilt when the registry or
    the rules changed since the last run (D31)."""
    fingerprint = registry_fingerprint(projects)
    row = session.get(SettingRow, RESOLVED_WITH_KEY)
    full = row is None or row.value_json != json.dumps(fingerprint)
    result = refresh(
        session, now_ms, settle_ms=settle_ms, resolver=resolver_for(projects), full=full
    )
    if row is None:
        session.add(SettingRow(key=RESOLVED_WITH_KEY, value_json=json.dumps(fingerprint)))
    else:
        row.value_json = json.dumps(fingerprint)
    session.flush()
    return result


class SessionJob:
    """Runs ``refresh_with_registry`` through the write queue (at start, then every
    5 minutes). ``load_projects`` reads the current registry inside the transaction."""

    def __init__(
        self,
        queue: WriteQueue,
        clock: Clock,
        *,
        idle_threshold_ms: int,
        load_projects: Callable[[Session], tuple[Project, ...]],
    ) -> None:
        self._queue = queue
        self._clock = clock
        self._settle_ms = idle_threshold_ms + SETTLE_MARGIN_MS
        self._load = load_projects
        self.last_result: RefreshResult | None = None

    def run(self) -> RefreshResult:
        now = self._clock.now_ms()
        result = self._queue.call(
            lambda s: refresh_with_registry(s, now, self._load(s), settle_ms=self._settle_ms)
        )
        self.last_result = result
        log.info(
            "sessions refreshed",
            extra={"kept": result.kept, "removed": result.removed, "written": result.written},
        )
        return result
