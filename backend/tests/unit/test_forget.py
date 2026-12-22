"""M5.7: deleting the history, and what stays (D49)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import Engine, delete, func, select
from sqlalchemy.orm import Session

from magnet.attribution import LearnedKind, Outcome
from magnet.attribution.explanations import has_titles
from magnet.database.engine import empty_wal
from magnet.database.models import (
    ActivitySessionRow,
    AttributionRow,
    Base,
    ContextLogRow,
    FileEventSource,
    FileEventType,
    FileOriginRow,
    FileRow,
    FileSearchRow,
    OriginSource,
    ReviewVerdict,
    ReviewVia,
    SessionEndReason,
    SessionProjectRow,
    SettingRow,
)
from magnet.database.repositories import attributions
from magnet.database.repositories import files as repo
from magnet.database.repositories.files import FileFacts, OriginData
from magnet.engine import forget as module
from magnet.engine import learned
from magnet.engine.focus import choose
from magnet.engine.forget import ACTIVITY, FILES, forget
from magnet.search import index
from magnet.search.parser import parse
from magnet.search.query import find
from tests.demo import HOUR, MINUTE, Demo, fill
from tests.web import NOW

# The user's own input, and what the engine keeps about itself.
KEPT = {
    "engine_state",
    "excluded_patterns",
    "project_aliases",
    "project_merges",
    "project_paths",
    "project_roots",
    "projects",
    "repositories",
    "settings",
}
TITLE = "Zanzibar contract draft"


def search(session: Session, text: str) -> list[str]:
    today = datetime.fromtimestamp(NOW / 1000, UTC).date()
    return [f.name for f in find(session, parse(text, today), tz=UTC).files]


def rows(session: Session, table: type[Base]) -> int:
    return session.scalar(select(func.count()).select_from(table)) or 0


@pytest.fixture
def filled(s: Session, d: Demo, engine: Engine) -> Callable[..., int]:
    """An invented history. Returns the deletion, in small steps."""
    fill(s, NOW)
    d.window(NOW - 3 * HOUR, "WINWORD.EXE", TITLE)
    file = d.file("from word.docx", 2 * HOUR, window=("WINWORD.EXE", TITLE))
    d.decided(file, Outcome.UNSURE, (1, 0.4))
    first = d.decided(file, Outcome.UNSURE, (1, 0.5))
    attributions.review(s, first, ReviewVerdict.INCORRECT, 1, ReviewVia.INBOX, NOW - HOUR)
    raw: dict[str, object] = {
        "process_name": "WINWORD.EXE", "window_title": TITLE, "context_at_ms": NOW - HOUR,
    }  # fmt: skip
    shot = FileFacts(
        path=r"C:\Users\sam\Pictures\Screenshots\Screenshot (4).png",
        ts=NOW - HOUR,
        origins=(OriginData(OriginSource.SCREENSHOT, raw=raw),),
    )
    index.update(s, repo.record_present(s, shot, FileEventType.CREATED, FileEventSource.WATCHER))
    session = ActivitySessionRow(
        started_at=NOW - HOUR, ended_at=NOW, end_reason=SessionEndReason.IDLE
    )
    s.add(session)
    s.flush()
    s.add(SessionProjectRow(session_id=session.id, project_id=1, share=0.5, confidence=1.0))
    choose(s, 1, NOW - HOUR)
    learned.forget(s, LearnedKind.TOKEN, "word", NOW - MINUTE)
    s.commit()
    assert all(rows(s, t) for t in ACTIVITY + FILES)

    def run(*, everything: bool) -> int:
        steps = []

        def call(step: Callable[[Session], int]) -> int:
            with Session(engine) as session, session.begin():
                steps.append(step(session))
            return steps[-1]

        forget(call, everything=everything)
        assert max(steps[:3]) <= module.BATCH
        s.rollback()  # see what the writer changed
        return len(steps)

    return run


def test_every_table_is_either_deleted_or_kept_on_purpose() -> None:
    deleted = [t.__tablename__ for t in ACTIVITY + FILES]
    assert set(Base.metadata.tables) == set(deleted) | KEPT
    assert not set(deleted) & KEPT


def test_the_activity_goes_and_the_files_stay(
    s: Session,
    filled: Callable[..., int],
    engine: Engine,
    migrated_db: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(module, "BATCH", 3)
    before = [rows(s, t) for t in FILES]
    assert len(search(s, "zanzibar")) == 2  # by the window that was in front
    projects = s.execute(select(AttributionRow.id, AttributionRow.project_id)).all()

    assert filled(everything=False) > 10  # in many small steps
    assert [rows(s, t) for t in ACTIVITY] == [0] * len(ACTIVITY)
    assert [rows(s, t) for t in FILES] == before
    assert s.execute(select(AttributionRow.id, AttributionRow.project_id)).all() == projects
    assert not any(has_titles(a.candidates_json) for a in s.scalars(select(AttributionRow)))
    assert search(s, "zanzibar") == []
    assert search(s, "word") == ["from word.docx"]  # by its own name
    assert s.scalars(select(FileSearchRow.app).where(FileSearchRow.app.is_not(None))).all() == []
    assert rows(s, FileOriginRow) == before[FILES.index(FileOriginRow)]
    assert s.scalar(select(func.count(FileOriginRow.raw_json))) == 0
    assert len(learned.load_facts(s)) >= 1  # answers still teach

    s.close()
    assert empty_wal(engine)
    for file in migrated_db.parent.iterdir():
        assert TITLE.encode() not in file.read_bytes(), file.name


def test_the_window_does_not_come_back_with_the_next_index_run(
    s: Session, filled: Callable[..., int]
) -> None:
    filled(everything=False)
    s.execute(delete(FileSearchRow))
    assert index.add_missing(s, 1_000) > 0
    assert s.scalar(select(func.count(FileSearchRow.app))) == 0
    assert s.scalar(select(func.count(FileSearchRow.title))) == 0


def test_everything_goes_but_what_the_user_typed_in(
    s: Session, filled: Callable[..., int], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(module, "BATCH", 3)
    kept = {n: s.scalar(select(func.count()).select_from(Base.metadata.tables[n])) for n in KEPT}
    assert kept["projects"] and kept["excluded_patterns"]
    filled(everything=True)
    assert [rows(s, t) for t in ACTIVITY + FILES] == [0] * len(ACTIVITY + FILES)
    assert s.get(SettingRow, learned.FORGOTTEN_KEY) is None
    kept["settings"] = (kept["settings"] or 0) - 1
    for name, n in kept.items():
        assert s.scalar(select(func.count()).select_from(Base.metadata.tables[name])) == n, name
    assert search(s, "") == []


def test_the_history_can_start_again(s: Session, filled: Callable[..., int]) -> None:
    filled(everything=True)
    d = Demo(s, NOW)
    file = d.file("new.pdf", host="docs.example")
    d.decided(file, Outcome.AUTO, (1, 0.9))
    s.commit()
    assert search(s, "new") == ["new.pdf"]
    assert (rows(s, FileRow), rows(s, ContextLogRow)) == (1, 0)
