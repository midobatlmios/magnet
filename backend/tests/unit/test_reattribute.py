"""M3.13: re-attribution adds new rows for unreviewed decisions only."""

from __future__ import annotations

import io
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from magnet.attribution import Decision, Outcome
from magnet.attribution.decision import MagnetEngine
from magnet.cli import main
from magnet.core.observations import ContextEvent
from magnet.database.engine import create_db_engine
from magnet.database.models import (
    AttributionRow,
    ContextLogRow,
    FileEventSource,
    FileEventType,
    ReviewVerdict,
    ReviewVia,
)
from magnet.database.repositories import attributions
from magnet.database.repositories import files as files_repo
from magnet.engine.decisions import load, store
from magnet.engine.reattribute import Summary, reattribute
from magnet.projects import registry
from magnet.projects.registry import ProjectChange

MIN = 60_000
T = 100 * MIN
IDLE = 5 * MIN
TITLE = "app.py - atlas-web - Visual Studio Code"


@pytest.fixture
def s(engine: Engine) -> Iterator[Session]:
    with Session(engine) as session:
        yield session


def setup(s: Session, window_at: int = T - 10_000) -> tuple[int, int]:
    """Atlas registered, VS Code on it, a download arriving at T, decided by an old engine."""
    pid = registry.add(
        s, ProjectChange(name="Atlas", add_paths=[(r"C:\Users\sam\Desktop\atlas-web", None)]), 1
    )
    s.add(ContextLogRow(ts=T - 20 * MIN, event=ContextEvent.FOREGROUND, process_name="firefox.exe"))
    s.add(
        ContextLogRow(
            ts=window_at, event=ContextEvent.FOREGROUND, process_name="Code.exe", window_title=TITLE
        )
    )
    s.flush()
    facts = files_repo.FileFacts(path=r"C:\Users\sam\Downloads\data.json", ts=T)
    file_id = files_repo.record_present(s, facts, FileEventType.CREATED, FileEventSource.WATCHER)
    return pid, file_id


def old_decision(as_of: int = T) -> Decision:
    return Decision(Outcome.UNATTRIBUTED, "inbox-1", as_of)


def run(s: Session, *, everything: bool = False, write: bool = True) -> Summary:
    return reattribute(
        s,
        MagnetEngine(),
        idle_threshold_ms=IDLE,
        now_ms=T + 99,
        everything=everything,
        write=write,
    )


def test_an_old_engines_decision_is_decided_again_as_a_new_row(s: Session) -> None:
    pid, f = setup(s)
    first = store(s, f, old_decision(), T)
    summary = run(s)
    assert (summary.considered, summary.changed, summary.unchanged, summary.failed) == (1, 1, 0, 0)
    assert dict(summary.moves) == {("unattributed", "auto"): 1}
    old, new = attributions.history(s, f)
    assert old.id == first and old.superseded_by == new.id
    assert load(old) == old_decision()  # the old row is unchanged
    assert (new.outcome.value, new.project_id, new.decided_at) == ("auto", pid, T + 99)
    assert new.engine_version == MagnetEngine.version


def test_this_engines_decisions_are_left_unless_everything(s: Session) -> None:
    _pid, f = setup(s)
    store(s, f, old_decision(), T)
    run(s)
    again = run(s)
    assert again.considered == 0
    everything = run(s, everything=True)
    assert (everything.considered, everything.unchanged, everything.changed) == (1, 1, 0)
    assert len(attributions.history(s, f)) == 2


def test_a_reviewed_decision_is_never_decided_again(s: Session) -> None:
    _pid, f = setup(s)
    a = store(s, f, old_decision(), T)
    attributions.review(s, a, ReviewVerdict.CORRECT, None, ReviewVia.INBOX, T + 5)
    assert run(s).considered == 0
    assert [r.id for r in attributions.history(s, f)] == [a]


def test_a_dry_run_writes_nothing(s: Session) -> None:
    _pid, f = setup(s)
    store(s, f, old_decision(), T)
    summary = run(s, write=False)
    assert summary.changed == 1
    assert len(s.scalars(select(AttributionRow)).all()) == 1


def test_the_original_context_delay_is_kept(s: Session) -> None:
    # VS Code came to the front 10 s after the arrival; the first decision could see it.
    _pid, f = setup(s, window_at=T + 10_000)
    store(s, f, old_decision(as_of=T + 20_000), T)
    run(s)
    new = attributions.current(s, f)
    assert new is not None and new.context_as_of == T + 20_000
    assert load(new).outcome in (Outcome.UNSURE, Outcome.AUTO)
    assert load(new).candidates  # VS Code just after the arrival was seen


def test_cli_without_a_database(isolated_env: Path) -> None:
    out = io.StringIO()
    assert main(["reattribute", "--dry-run"], out=out, err=io.StringIO()) == 0
    assert "No database yet" in out.getvalue()


@pytest.mark.parametrize("dry", [["--dry-run"], []])
def test_cli_uses_the_users_own_limits(
    isolated_env: Path, monkeypatch: pytest.MonkeyPatch, dry: list[str]
) -> None:
    def run_cli(*args: str) -> str:
        out = io.StringIO()
        assert main([*args], out=out, err=io.StringIO()) == 0
        return out.getvalue()

    run_cli("db", "upgrade")
    db = create_db_engine(isolated_env / "Magnet" / "magnet.db")
    with Session(db) as s, s.begin():
        _, file_id = setup(s)
        store(s, file_id, old_decision(), T)
    db.dispose()
    assert "unattributed -> auto" in run_cli("reattribute", "--dry-run").replace("  ", " ")
    monkeypatch.setenv("MAGNET_AUTO_MIN_SCORE", "0.999")
    assert "auto" not in run_cli("reattribute", *dry)


def test_cli_dry_run_and_run(isolated_env: Path) -> None:
    out = io.StringIO()
    assert main(["db", "upgrade"], out=out, err=io.StringIO()) == 0
    out = io.StringIO()
    assert main(["reattribute", "--dry-run"], out=out, err=io.StringIO()) == 0
    assert "0 unreviewed decisions looked at" in out.getvalue()
    out = io.StringIO()
    assert main(["reattribute"], out=out, err=io.StringIO()) == 0
    assert "0 decisions decided again" in out.getvalue()
