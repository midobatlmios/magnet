"""M3.5: activity sessions derived from the context log."""

from __future__ import annotations

from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from sqlalchemy import Engine, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from magnet.attribution import Project
from magnet.core.clock import FakeClock
from magnet.core.observations import ContextEvent as E
from magnet.core.observations import WindowObservation
from magnet.database import migrate
from magnet.database.engine import create_db_engine
from magnet.database.models import (
    ActivitySessionRow,
    ContextLogRow,
    ProjectRow,
    SessionEndReason,
    SessionProjectRow,
)
from magnet.database.write_queue import WriteQueue
from magnet.engine.inputs import load_projects
from magnet.sessions import manager
from magnet.sessions.manager import (
    DerivedSession,
    ProjectShare,
    Resolution,
    SessionJob,
    derive_sessions,
    refresh,
    refresh_with_registry,
)

R = SessionEndReason
S = 1_000  # one second in ms


def w(
    ts: int, process: str = "code.exe", title: str = "x", *, excluded: bool = False
) -> WindowObservation:
    if excluded:
        return WindowObservation(ts=ts, event=E.FOREGROUND, excluded=True)
    return WindowObservation(ts=ts, event=E.FOREGROUND, process_name=process, window_title=title)


def m(ts: int, event: E) -> WindowObservation:
    return WindowObservation(ts=ts, event=event)


def spans(sessions: list[DerivedSession]) -> list[tuple[int, int | None, R | None]]:
    return [(s.started_at, s.ended_at, s.end_reason) for s in sessions]


# ------------------------------------------------------------------ derivation


@pytest.mark.parametrize(
    ("block", "lift", "reason"),
    [
        (E.IDLE_START, E.IDLE_END, R.IDLE),
        (E.LOCK, E.UNLOCK, R.LOCK),
        (E.SUSPEND, E.RESUME, R.SLEEP),
        (E.PAUSED, E.UNPAUSED, R.PAUSE),
    ],
)
def test_a_block_ends_the_session_and_its_lift_starts_the_next(
    block: E, lift: E, reason: R
) -> None:
    recs = [m(0, E.ENGINE_START), w(10 * S), m(60 * S, block), m(100 * S, lift), w(110 * S)]
    assert spans(derive_sessions(recs, now_ms=200 * S)) == [
        (0, 60 * S, reason),
        (100 * S, None, None),
    ]


def test_engine_stop_and_a_start_without_stop() -> None:
    recs = [
        m(0, E.ENGINE_START),
        w(5 * S),
        m(20 * S, E.ENGINE_STOP),
        m(30 * S, E.ENGINE_START),
        w(40 * S),
        w(50 * S),  # then the engine dies
        m(90 * S, E.ENGINE_START),
    ]
    assert spans(derive_sessions(recs, now_ms=95 * S)) == [
        (0, 20 * S, R.STOP),
        (30 * S, 50 * S, R.STOP),  # ends at its last record
        (90 * S, None, None),
    ]


def test_overlapping_blocks_end_once_and_resume_only_when_all_are_lifted() -> None:
    recs = [
        m(0, E.ENGINE_START),
        m(60 * S, E.IDLE_START),
        m(70 * S, E.LOCK),
        m(80 * S, E.UNLOCK),  # still idle
        w(85 * S),  # a title change while idle does not start a session
        m(90 * S, E.IDLE_END),
    ]
    assert spans(derive_sessions(recs, now_ms=95 * S)) == [
        (0, 60 * S, R.IDLE),
        (90 * S, None, None),
    ]


def test_back_dated_idle_start_ends_the_session_at_the_last_input() -> None:
    # idle_start is written 5 min after the last input but stamped at it: sorted by time,
    # a later title change (a video playing) comes after it.
    recs = sorted(
        [m(0, E.ENGINE_START), w(10 * S), w(400 * S, title="video"), m(100 * S, E.IDLE_START)],
        key=lambda r: r.ts,
    )
    assert spans(derive_sessions(recs, now_ms=500 * S)) == [(0, 100 * S, R.IDLE)]


def test_no_session_of_no_length() -> None:
    recs = [m(0, E.ENGINE_START), m(0, E.PAUSED), m(50 * S, E.UNPAUSED)]
    assert spans(derive_sessions(recs, now_ms=60 * S)) == [(50 * S, None, None)]


def test_log_without_engine_start_opens_at_first_record() -> None:
    assert spans(derive_sessions([w(7 * S), m(9 * S, E.LOCK)], now_ms=10 * S)) == [
        (7 * S, 9 * S, R.LOCK)
    ]


def resolver(win: WindowObservation) -> Resolution | None:
    return {
        "code.exe": Resolution(1, 0.8),
        "idea64.exe": Resolution(2, 0.6),
        "term.exe": Resolution(1, 0.4),
    }.get(win.process_name or "")


def test_project_shares_are_time_in_front() -> None:
    recs = [
        m(0, E.ENGINE_START),
        w(0, "code.exe"),  # 1: 0-40
        w(40 * S, "idea64.exe"),  # 2: 40-60
        w(60 * S, "term.exe"),  # 1: 60-80 (weaker)
        w(80 * S, excluded=True),  # nobody: 80-90
        w(90 * S, "firefox.exe"),  # nobody: 90-100
        m(100 * S, E.LOCK),
    ]
    [s] = derive_sessions(recs, now_ms=200 * S, resolver=resolver)
    assert [(p.project_id, p.share) for p in s.projects] == [(1, 0.6), (2, 0.2)]
    assert [p.confidence for p in s.projects] == pytest.approx([(40 * 0.8 + 20 * 0.4) / 60, 0.6])


def test_window_left_in_front_counts_after_unlock_and_open_session_counts_until_now() -> None:
    recs = [m(0, E.ENGINE_START), w(0, "code.exe"), m(10 * S, E.LOCK), m(20 * S, E.UNLOCK)]
    first, second = derive_sessions(recs, now_ms=30 * S, resolver=resolver)
    assert first.projects == (ProjectShare(1, 1.0, 0.8),)
    assert second.ended_at is None and second.projects == (ProjectShare(1, 1.0, 0.8),)


def test_engine_start_forgets_the_window() -> None:
    recs = [
        w(0, "code.exe"),
        m(10 * S, E.ENGINE_STOP),
        m(20 * S, E.ENGINE_START),
        m(30 * S, E.LOCK),
    ]
    first, second = derive_sessions(recs, now_ms=40 * S, resolver=resolver)
    assert first.projects and second.projects == ()


def test_resolver_confidence_is_checked() -> None:
    with pytest.raises(ValueError, match="confidence"):
        derive_sessions(
            [w(0), m(5 * S, E.LOCK)], now_ms=9 * S, resolver=lambda _w: Resolution(1, 1.5)
        )


# ------------------------------------------------------------------ schema


def test_upgrade_and_downgrade(tmp_path: Path) -> None:
    db = tmp_path / "m.db"
    migrate.upgrade(db)
    eng = create_db_engine(db)
    try:
        assert {"activity_sessions", "session_projects"} <= set(inspect(eng).get_table_names())
        migrate.downgrade(db, "0007")
        assert {"activity_sessions", "session_projects"}.isdisjoint(inspect(eng).get_table_names())
        migrate.upgrade(db)
    finally:
        eng.dispose()


def test_constraints_and_cascade(engine: Engine) -> None:
    with Session(engine) as s:
        p = ProjectRow(name="Magnet", created_at=1, updated_at=1)
        a = ActivitySessionRow(started_at=10, ended_at=20, end_reason=R.LOCK)
        s.add_all([p, a])
        s.flush()
        s.add(SessionProjectRow(session_id=a.id, project_id=p.id, share=0.5, confidence=0.7))
        s.commit()
        for bad in (
            ActivitySessionRow(started_at=10, ended_at=5, end_reason=R.LOCK),
            ActivitySessionRow(started_at=10, ended_at=20, end_reason=None),
            ActivitySessionRow(started_at=10, ended_at=None, end_reason=R.IDLE),
            SessionProjectRow(session_id=a.id, project_id=p.id, share=1.5, confidence=0.7),
        ):
            s.add(bad)
            with pytest.raises(IntegrityError):
                s.flush()
            s.rollback()
        s.execute(text("DELETE FROM activity_sessions"))
        s.commit()
        assert s.scalars(select(SessionProjectRow)).all() == []


# ------------------------------------------------------------------ refresh


def log(s: Session, recs: list[WindowObservation]) -> None:
    s.add_all(
        ContextLogRow(
            ts=r.ts,
            event=r.event,
            process_name=r.process_name,
            window_title=r.window_title,
            excluded=r.excluded,
        )
        for r in recs
    )
    s.flush()


def stored(s: Session) -> list[tuple[int, int | None, R | None]]:
    rows = s.scalars(select(ActivitySessionRow).order_by(ActivitySessionRow.started_at))
    return [(r.started_at, r.ended_at, r.end_reason) for r in rows]


SETTLE = 600 * S


def test_refresh_keeps_final_sessions_and_rebuilds_the_rest(engine: Engine) -> None:
    with Session(engine) as s:
        log(s, [m(0, E.ENGINE_START), w(0), m(100 * S, E.LOCK), m(200 * S, E.UNLOCK), w(300 * S)])
        r1 = refresh(s, 400 * S, settle_ms=SETTLE)
        assert (r1.written, r1.open) == (2, True)
        assert stored(s) == [(0, 100 * S, R.LOCK), (200 * S, None, None)]

        log(s, [m(2_000 * S, E.LOCK), m(2_100 * S, E.UNLOCK)])
        first_id = s.scalars(select(ActivitySessionRow.id).order_by(ActivitySessionRow.id)).first()
        r2 = refresh(s, 2_200 * S, settle_ms=SETTLE)
        assert (r2.kept, r2.removed, r2.written) == (1, 1, 2)
        assert stored(s) == [
            (0, 100 * S, R.LOCK),
            (200 * S, 2_000 * S, R.LOCK),
            (2_100 * S, None, None),
        ]
        assert s.get(ActivitySessionRow, first_id) is not None  # final: untouched

        before = stored(s)
        r3 = refresh(s, 2_200 * S, settle_ms=SETTLE)  # nothing new; 2,000 s is not final yet
        assert stored(s) == before and (r3.kept, r3.written) == (1, 2)
        refresh(s, 2_200 * S, settle_ms=SETTLE, full=True)
        assert stored(s) == before


def test_refresh_after_a_kept_session_keeps_the_window_in_front(engine: Engine) -> None:
    with Session(engine) as s:
        p = ProjectRow(name="Magnet", created_at=1, updated_at=1)
        s.add(p)
        s.flush()

        def res(win: WindowObservation) -> Resolution | None:
            return Resolution(p.id, 0.8) if win.process_name == "code.exe" else None

        log(s, [m(0, E.ENGINE_START), w(0), m(100 * S, E.LOCK)])
        refresh(s, 1_000 * S, settle_ms=SETTLE, resolver=res)
        log(s, [m(1_000 * S, E.UNLOCK), m(1_100 * S, E.LOCK)])
        refresh(s, 3_000 * S, settle_ms=SETTLE, resolver=res)  # first session is final now
        rows = s.scalars(select(SessionProjectRow).order_by(SessionProjectRow.session_id)).all()
        assert [(r.share, r.confidence) for r in rows] == [(1.0, 0.8), (1.0, 0.8)]


def test_idle_start_dated_before_its_run_does_not_reach_into_the_run_before(
    engine: Engine,
) -> None:
    with Session(engine) as s:
        # Evening work, a shutdown, and a new run whose user was already idle at its start.
        log(s, [m(0, E.ENGINE_START), w(10 * S)])
        log(s, [m(50_000 * S, E.ENGINE_START), w(50_001 * S), m(49_970 * S, E.IDLE_START)])
        log(s, [m(50_600 * S, E.IDLE_END)])
        refresh(s, 50_700 * S, settle_ms=SETTLE, full=True)
        assert stored(s) == [(0, 10 * S, R.STOP), (50_600 * S, None, None)]


def test_refresh_reads_an_idle_start_dated_before_the_last_kept_session_ended(
    engine: Engine,
) -> None:
    with Session(engine) as s:
        # The engine died at 100 s and was back at 120 s; the last input was at 90 s.
        log(s, [m(0, E.ENGINE_START), w(100 * S), m(120 * S, E.ENGINE_START)])
        refresh(s, 130 * S, settle_ms=5 * S)
        log(s, [m(90 * S, E.IDLE_START), m(500 * S, E.IDLE_END)])
        r = refresh(s, 510 * S, settle_ms=5 * S)
        expected = [(0, 100 * S, R.STOP), (500 * S, None, None)]
        assert r.kept == 1 and stored(s) == expected
        refresh(s, 510 * S, settle_ms=5 * S, full=True)
        assert stored(s) == expected


_EVENTS = [
    E.ENGINE_START,
    E.ENGINE_STOP,
    E.IDLE_START,
    E.IDLE_END,
    E.LOCK,
    E.UNLOCK,
    E.SUSPEND,
    E.RESUME,
    E.PAUSED,
    E.UNPAUSED,
]
_step = st.one_of(
    st.sampled_from(_EVENTS).map(lambda e: ("m", e)),
    st.sampled_from(["code.exe", "idea64.exe", "term.exe", "firefox.exe", "*"]).map(
        lambda p: ("w", p)
    ),
    # idle_start: right behind an engine start it is dated this many seconds before it
    st.integers(1, 400).map(lambda back: ("b", back)),
)


@settings(
    max_examples=60, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(steps=st.lists(_step, min_size=1, max_size=40), cuts=st.sets(st.integers(1, 39), max_size=5))
def test_refresh_in_steps_equals_one_full_rebuild(
    engine: Engine, steps: list[tuple[str, object]], cuts: set[int]
) -> None:
    recs = []
    for i, (kind, x) in enumerate(steps):
        ts = (i + 1) * 100 * S
        if kind == "m":
            assert isinstance(x, E)
            recs.append(m(ts, x))
        elif kind == "b":
            assert isinstance(x, int)
            after_start = bool(recs) and recs[-1].event is E.ENGINE_START
            recs.append(m(max(0, i * 100 - x) * S if after_start else ts, E.IDLE_START))
        else:
            recs.append(w(ts, excluded=True) if x == "*" else w(ts, str(x)))
    with Session(engine) as s:
        s.execute(text("DELETE FROM session_projects"))
        s.execute(text("DELETE FROM activity_sessions"))
        s.execute(text("DELETE FROM context_log"))
        p1 = ProjectRow(name="One", created_at=1, updated_at=1)
        p2 = ProjectRow(name="Two", created_at=1, updated_at=1)
        s.add_all([p1, p2])
        s.flush()
        ids = {1: p1.id, 2: p2.id}

        def res(win: WindowObservation) -> Resolution | None:
            r = resolver(win)
            return None if r is None else Resolution(ids[r.project_id], r.confidence)

        done = 0
        for cut in [*sorted(c for c in cuts if c < len(recs)), len(recs)]:
            log(s, recs[done:cut])
            done = cut
            refresh(s, (cut * 100 + 50) * S, settle_ms=150 * S, resolver=res)

        def snapshot() -> list[tuple[object, ...]]:
            out: list[tuple[object, ...]] = []
            for a in s.scalars(select(ActivitySessionRow).order_by(ActivitySessionRow.started_at)):
                projects = s.scalars(
                    select(SessionProjectRow)
                    .where(SessionProjectRow.session_id == a.id)
                    .order_by(SessionProjectRow.project_id)
                ).all()
                out.append(
                    (
                        a.started_at,
                        a.ended_at,
                        a.end_reason,
                        tuple(
                            (x.project_id, round(x.share, 9), round(x.confidence, 9))
                            for x in projects
                        ),
                    )
                )
            return out

        stepwise = snapshot()
        refresh(s, (len(recs) * 100 + 50) * S, settle_ms=150 * S, resolver=res, full=True)
        assert stepwise == snapshot()
        s.rollback()


def test_job_runs_through_the_writer(engine: Engine) -> None:
    with Session(engine) as s:
        log(s, [m(0, E.ENGINE_START), w(0), m(100 * S, E.LOCK)])
        s.commit()
    with WriteQueue(engine) as q:
        job = SessionJob(
            q, FakeClock(200 * S), idle_threshold_ms=300 * S, load_projects=load_projects
        )
        result = job.run()
    assert (result.written, result.open) == (1, False) and job.last_result is result
    with Session(engine) as s:
        assert stored(s) == [(0, 100 * S, R.LOCK)]


def test_new_derivation_rules_rebuild_old_sessions(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    with Session(engine) as s:
        log(s, [m(0, E.ENGINE_START), w(10 * S), m(5_000 * S, E.ENGINE_START)])
        monkeypatch.setattr(manager, "DERIVATION_VERSION", 1)
        refresh_with_registry(s, 5_000 * S, (), settle_ms=SETTLE)
        # What the first version stored for an evening whose next run started idle.
        first = s.scalars(select(ActivitySessionRow).order_by(ActivitySessionRow.id)).first()
        assert first is not None
        first.ended_at = 4_000 * S
        s.flush()
        refresh_with_registry(s, 5_000 * S, (), settle_ms=SETTLE)
        assert stored(s)[0] == (0, 4_000 * S, R.STOP)  # final: kept
        monkeypatch.undo()
        refresh_with_registry(s, 5_000 * S, (), settle_ms=SETTLE)
        assert stored(s)[0] == (0, 10 * S, R.STOP)


def code(ts: int, folder: str) -> WindowObservation:
    return WindowObservation(
        ts=ts,
        event=E.FOREGROUND,
        process_name="Code.exe",
        window_title=f"main.py - {folder} - Visual Studio Code",
    )


def test_registry_change_rebuilds_old_sessions_with_the_window_rules(engine: Engine) -> None:
    with Session(engine) as s:
        log(s, [m(0, E.ENGINE_START), code(0, "atlas-web"), m(100 * S, E.LOCK)])
        refresh_with_registry(s, 10_000 * S, (), settle_ms=SETTLE)
        assert s.scalars(select(SessionProjectRow)).all() == []

        p = ProjectRow(name="Atlas", created_at=1, updated_at=1)
        s.add(p)
        s.flush()
        atlas = (Project(p.id, "Atlas", (r"C:\Users\sam\Desktop\atlas-web",)),)
        result = refresh_with_registry(s, 10_000 * S, atlas, settle_ms=SETTLE)
        assert result.removed == 1  # final, but rebuilt: the registry changed
        [row] = s.scalars(select(SessionProjectRow)).all()
        assert (row.project_id, row.share, row.confidence) == (p.id, 1.0, 0.85)

        again = refresh_with_registry(s, 10_000 * S, atlas, settle_ms=SETTLE)
        assert (again.kept, again.removed) == (1, 0)  # same registry: kept
