"""M3.11: attributions and reviews tables (append-only) and their title retention."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import Engine, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from magnet.attribution import (
    ArrivingFile,
    AttributionInputs,
    Decision,
    Focus,
    Outcome,
    Project,
)
from magnet.attribution.decision import MagnetEngine
from magnet.core.errors import MagnetError
from magnet.core.observations import ContextEvent, WindowObservation
from magnet.database import migrate
from magnet.database.engine import create_db_engine
from magnet.database.models import (
    AttributionOutcome,
    AttributionRow,
    FileRow,
    ProjectRow,
    ReviewRow,
    ReviewVerdict,
    ReviewVia,
)
from magnet.database.repositories import attributions
from magnet.engine.decisions import load, store, to_row
from magnet.privacy.retention import redact_batch

TABLES = {"attributions", "reviews"}
T = 1_000_000_000
TITLE = "app.py - atlas-web - Visual Studio Code"


def add_file(s: Session, n: int = 1) -> int:
    f = FileRow(
        original_name=f"f{n}.pdf",
        current_path=rf"C:\Downloads\f{n}.pdf",
        path_key=rf"c:\downloads\f{n}.pdf",
        first_seen_at=T,
        last_seen_at=T,
    )
    s.add(f)
    s.flush()
    return f.id


def add_project(s: Session, name: str = "Atlas") -> int:
    p = ProjectRow(name=name, created_at=1, updated_at=1)
    s.add(p)
    s.flush()
    return p.id


def decide(pid: int, *, title: bool = True, as_of: int = T) -> Decision:
    atlas = Project(pid, "Atlas", (r"C:\Users\sam\Desktop\atlas-web",))
    windows: tuple[WindowObservation, ...] = ()
    if title:
        windows = (
            WindowObservation(
                as_of - 5_000, ContextEvent.FOREGROUND, "Code.exe", window_title=TITLE
            ),
        )
    return MagnetEngine().decide(
        AttributionInputs(
            ArrivingFile(r"C:\Downloads\a.pdf", as_of),
            (atlas,),
            windows=windows,
            focus=Focus(pid, as_of - 60_000) if title else None,  # with the window: decided
        )
    )


# ------------------------------------------------------------------ schema


def test_upgrade_and_downgrade_touch_only_these_tables(migrated_db: Path) -> None:
    migrate.downgrade(migrated_db, "0008")
    eng = create_db_engine(migrated_db)
    try:
        assert set(inspect(eng).get_table_names()).isdisjoint(TABLES)
        with Session(eng) as s, s.begin():
            add_project(s, "kept")
        migrate.upgrade(migrated_db)
        assert set(inspect(eng).get_table_names()) >= TABLES
        with Session(eng) as s:
            assert s.scalars(select(ProjectRow.name)).all() == ["kept"]
    finally:
        eng.dispose()


def test_an_automatic_decision_needs_a_project_and_only_it(engine: Engine) -> None:
    with Session(engine) as s:
        f = add_file(s)
        new = to_row(f, decide(add_project(s)), T)
        s.add(AttributionRow(**_row(new, project_id=None)))
        with pytest.raises(IntegrityError):
            s.flush()


def _row(new: attributions.NewAttribution, **changes: object) -> dict[str, object]:
    values = {k: getattr(new, k) for k in new.__slots__}
    values.update(changes)
    return values


def test_a_skipped_review_names_no_project_in_the_table_too(engine: Engine) -> None:
    with Session(engine) as s:
        pid = add_project(s)
        a = store(s, add_file(s), decide(pid), T)
        s.add(
            ReviewRow(
                attribution_id=a,
                verdict=ReviewVerdict.SKIPPED,
                correct_project_id=pid,
                reviewed_at=T,
                via=ReviewVia.INBOX,
            )
        )
        with pytest.raises(IntegrityError):
            s.flush()


# ------------------------------------------------------------------ decisions


def test_store_and_load_round_trip(engine: Engine) -> None:
    with Session(engine) as s, s.begin():
        pid = add_project(s)
        d = decide(pid)
        a = store(s, add_file(s), d, T + 1)
        row = s.get(AttributionRow, a)
        assert row is not None
        assert load(row) == d
        assert (row.outcome, row.project_id, row.decided_at) == (
            AttributionOutcome.AUTO,
            pid,
            T + 1,
        )
        assert row.has_titles and row.checks_json is not None


def test_a_new_decision_supersedes_and_keeps_the_old_one(engine: Engine) -> None:
    with Session(engine) as s, s.begin():
        pid = add_project(s)
        f = add_file(s)
        first = store(s, f, decide(pid), T)
        second = store(s, f, decide(pid, title=False), T + 10)
        old, new = attributions.history(s, f)
        assert (old.id, old.superseded_by, new.id, new.superseded_by) == (
            first,
            second,
            second,
            None,
        )
        assert attributions.current(s, f) is new
        assert load(old) == decide(pid)  # the old decision itself is unchanged
        third = store(s, f, decide(pid), T + 20)
        assert [r.superseded_by for r in attributions.history(s, f)] == [second, third, None]


def test_a_reviewed_decision_is_never_replaced(engine: Engine) -> None:
    with Session(engine) as s, s.begin():
        pid = add_project(s)
        f = add_file(s)
        a = store(s, f, decide(pid), T)
        attributions.review(s, a, ReviewVerdict.CORRECT, pid, ReviewVia.INBOX, T + 5)
        with pytest.raises(MagnetError, match="reviewed"):
            store(s, f, decide(pid, title=False), T + 10)
        assert [r.id for r in attributions.history(s, f)] == [a]


def test_reviews_are_appended_and_the_newest_counts(engine: Engine) -> None:
    with Session(engine) as s, s.begin():
        atlas, other = add_project(s), add_project(s, "Other")
        a = store(s, add_file(s), decide(atlas), T)
        attributions.review(s, a, ReviewVerdict.CORRECT, atlas, ReviewVia.INBOX, T + 1)
        attributions.review(s, a, ReviewVerdict.INCORRECT, other, ReviewVia.SEARCH, T + 2)
        latest = attributions.latest_review(s, a)
        assert latest is not None and latest.correct_project_id == other
        assert len(s.scalars(select(ReviewRow)).all()) == 2
        row = s.get(AttributionRow, a)
        assert row is not None and row.project_id == atlas  # the decision did not change


@pytest.mark.parametrize(
    ("verdict", "project", "message"),
    [
        (ReviewVerdict.SKIPPED, 1, "skipped"),
        (ReviewVerdict.CORRECT, None, "correct"),
        (ReviewVerdict.INCORRECT, 1, "incorrect"),
    ],
)
def test_reviews_must_make_sense(
    engine: Engine, verdict: ReviewVerdict, project: int | None, message: str
) -> None:
    with Session(engine) as s:
        pid = add_project(s)
        a = store(s, add_file(s), decide(pid), T)
        with pytest.raises(MagnetError, match=message):
            attributions.review(s, a, verdict, pid if project else None, ReviewVia.INBOX, T)


def test_an_unsure_decision_can_be_reviewed_as_no_project(engine: Engine) -> None:
    with Session(engine) as s, s.begin():
        a = store(
            s,
            add_file(s),
            MagnetEngine().decide(AttributionInputs(ArrivingFile(r"C:\Downloads\x.pdf", T), ())),
            T,
        )
        attributions.review(s, a, ReviewVerdict.CORRECT, None, ReviewVia.INBOX, T)
        row = s.get(AttributionRow, a)
        assert row is not None and row.outcome is AttributionOutcome.UNATTRIBUTED
        assert load(row).outcome is Outcome.UNATTRIBUTED


def test_merged_projects_are_read_as_the_one_they_became_part_of() -> None:
    assert attributions.current_project(3, {3: 1}) == 1
    assert attributions.current_project(2, {3: 1}) == 2
    assert attributions.current_project(None, {3: 1}) is None


# ------------------------------------------------------------------ retention


def test_retention_clears_titles_in_old_decisions_only(engine: Engine) -> None:
    with Session(engine) as s, s.begin():
        pid = add_project(s)
        old = store(s, add_file(s, 1), decide(pid, as_of=T), T)
        new = store(s, add_file(s, 2), decide(pid, as_of=T + 10_000_000), T)
    with Session(engine) as s, s.begin():
        result = redact_batch(s, cutoff=T + 1)
        assert result.decision_titles == 1
        assert result.total >= 1
    with Session(engine) as s:
        o, n = s.get(AttributionRow, old), s.get(AttributionRow, new)
        assert o is not None and n is not None
        assert TITLE not in o.candidates_json and not o.has_titles
        assert TITLE in n.candidates_json and n.has_titles
        cleared = load(o)
        assert [e.reason for c in cleared.candidates for e in c.evidence] == [
            e.reason for c in decide(pid).candidates for e in c.evidence
        ]
    with Session(engine) as s, s.begin():
        assert redact_batch(s, cutoff=T + 1).decision_titles == 0  # visited once


def test_retention_does_not_stop_on_an_unreadable_decision(engine: Engine) -> None:
    with Session(engine) as s, s.begin():
        pid = add_project(s)
        a = store(s, add_file(s), decide(pid), T)
        row = s.get(AttributionRow, a)
        assert row is not None
        row.candidates_json = "{not json " + TITLE
    with Session(engine) as s, s.begin():
        assert redact_batch(s, cutoff=T + 1).decision_titles == 1
    with Session(engine) as s:
        row = s.get(AttributionRow, a)
        assert row is not None and TITLE not in row.candidates_json and not row.has_titles
