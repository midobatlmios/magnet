"""M2.3: replay shows the engine what Magnet knew at arrival, and nothing later."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from magnet.attribution import AttributionInputs, Candidate, Decision, Outcome
from magnet.core.observations import ContextEvent as Ev
from magnet.core.observations import OriginSource
from magnet.database.models import ContextLogRow, FileEventSource, FileEventType, FileRow
from magnet.database.repositories import files as files_repo
from magnet.evaluation.replay import Case, ReplayError, cases, replay
from magnet.projects import registry
from magnet.projects.registry import ProjectChange

MIN = 60_000
T = 100 * MIN
IDLE = 5 * MIN


@pytest.fixture
def s(engine: Engine) -> Iterator[Session]:
    with Session(engine) as session:
        yield session


def ctx(s: Session, ts: int, event: Ev = Ev.FOREGROUND, title: str | None = None) -> None:
    """Rows get their id in call order = the order in which Magnet wrote them."""
    s.add(ContextLogRow(ts=ts, event=event, window_title=title))
    s.flush()


def arrive(
    s: Session,
    path: str = "C:\\D\\new.pdf",
    ts: int = T,
    source: FileEventSource = FileEventSource.WATCHER,
    kind: FileEventType = FileEventType.CREATED,
    **kw: object,
) -> str:
    facts = files_repo.FileFacts(path=path, ts=ts, **kw)  # type: ignore[arg-type]
    file_id = files_repo.record_present(s, facts, kind, source)
    return s.get_one(FileRow, file_id).public_id


def one(s: Session, file: str, delay: int = 0) -> Case:
    (case,) = cases(s, [file], idle_threshold_ms=IDLE, context_delay_ms=delay)
    return case


def seen(s: Session, file: str, delay: int = 0) -> list[tuple[int, Ev]]:
    return [(w.ts, w.event) for w in one(s, file, delay).inputs.windows]


def test_window_range(s: Session) -> None:
    ctx(s, T - 60 * MIN, title="too old")
    ctx(s, T - 40 * MIN, title="still in front when the 15 minutes start")
    ctx(s, T - 5 * MIN, title="b")
    ctx(s, T, title="at arrival")
    ctx(s, T + 1, title="after")
    f = arrive(s)
    assert [t for t, _ in seen(s, f)] == [T - 40 * MIN, T - 5 * MIN, T]
    assert seen(s, f, delay=1)[-1][0] == T + 1


def test_idle_is_unknown_until_the_threshold_has_passed(s: Session) -> None:
    ctx(s, T - 9 * MIN)
    ctx(s, T - 4 * MIN, Ev.IDLE_START)  # written one minute after the arrival
    early = arrive(s)
    later = arrive(s, "C:\\D\\later.pdf", T + 2 * MIN)
    assert Ev.IDLE_START not in {e for _, e in seen(s, early)}
    assert Ev.IDLE_START in {e for _, e in seen(s, later)}


def test_idle_noticed_after_a_sleep_is_unknown_before_it(s: Session) -> None:
    """Back-dated by far more than the threshold: only the writing order tells."""
    ctx(s, T - 14 * MIN)
    ctx(s, T + 1, Ev.SUSPEND)
    ctx(s, T + 60 * MIN, Ev.RESUME)
    ctx(s, T - 10 * MIN, Ev.IDLE_START)
    assert seen(s, arrive(s)) == [(T - 14 * MIN, Ev.FOREGROUND)]


def test_sleep_is_unknown_until_resume(s: Session) -> None:
    ctx(s, T - 9 * MIN)
    ctx(s, T - 8 * MIN, Ev.SUSPEND)
    ctx(s, T - 7 * MIN, Ev.RESUME)
    ctx(s, T - 1, Ev.SUSPEND)
    ctx(s, T + 600 * MIN, Ev.RESUME)
    assert [e for _, e in seen(s, arrive(s))] == [Ev.FOREGROUND, Ev.SUSPEND, Ev.RESUME]


def test_file_activity(s: Session) -> None:
    arrive(s, "C:\\D\\old.txt", T - 16 * MIN)
    arrive(s, "C:\\P\\a.py", T - 3 * MIN)
    arrive(s, "C:\\P\\scan.py", T - 2 * MIN, FileEventSource.RESCAN)
    f = arrive(s)
    arrive(s, "C:\\D\\slow-download.zip", T - MIN)  # started before, written afterwards
    arrive(s, "C:\\P\\b.py", T + 1)
    assert [a.path for a in one(s, f).inputs.file_activity] == ["C:\\P\\a.py"]


def test_file_as_it_arrived(s: Session) -> None:
    ident: dict[str, Any] = {"volume_serial": 1, "file_id_128": b"a" * 16}
    shot = files_repo.OriginData(
        OriginSource.SCREENSHOT,
        raw={"window_title": "Shop", "process_name": "firefox.exe", "window_since_ms": 5},
    )
    f = arrive(s, size=10, file_type="image", origins=(shot,), **ident)
    moved = files_repo.FileFacts(path="C:\\P\\renamed.pdf", ts=T + 5, **ident)
    got = one(s, f).inputs.file
    assert got.size == 10 and got.live
    assert got.origins[0].window is not None
    assert (got.origins[0].window.window_title, got.origins[0].window.ts) == ("Shop", 5)

    files_repo.record_moved(s, got.path, moved, FileEventSource.WATCHER)
    arrive(s, "C:\\P\\renamed.pdf", T + 9, size=99, kind=FileEventType.MODIFIED, **ident)
    got = one(s, f).inputs.file
    assert got.path == "C:\\D\\new.pdf" and got.arrived_at == T
    assert got.size is None  # the size at arrival is no longer known

    late = arrive(s, "C:\\D\\x", source=FileEventSource.STARTUP)
    assert not one(s, late).inputs.file.live


def test_screenshot_window_replaced_by_a_later_save_is_ignored(s: Session) -> None:
    raw: dict[str, object] = {"window_title": "Save As", "window_since_ms": T + 22_000}
    f = arrive(s, origins=(files_repo.OriginData(OriginSource.SCREENSHOT, raw=raw),))
    (origin,) = one(s, f).inputs.file.origins
    assert origin.source is OriginSource.SCREENSHOT and origin.window is None


def test_projects_and_redacted_titles(s: Session) -> None:
    registry.add(
        s,
        ProjectChange(name="P", add_paths=[("C:\\1", None), ("C:\\2", None)], add_aliases=["PP"]),
        1,
    )
    registry.edit(s, "P", ProjectChange(primary="C:\\2"), 2)
    registry.add(s, ProjectChange(name="gone", archived=True), 1)
    s.add(ContextLogRow(ts=T - 1, event=Ev.FOREGROUND, title_redacted=True))
    case = one(s, arrive(s))
    (p,) = case.inputs.projects
    assert p.paths == ("C:\\2", "C:\\1") and p.aliases[0].value == "PP"
    assert case.redacted_titles == 1


# ------------------------------------------------------------------ running an engine


class Fake:
    version = "fake-1"

    def __init__(self, **change: object) -> None:
        self.change = change
        self.calls = 0

    def decide(self, inputs: AttributionInputs) -> Decision:
        self.calls += 1
        if self.change.get("flaky"):
            return Decision(Outcome.UNATTRIBUTED, f"fake-{self.calls}", inputs.as_of)
        pid = self.change.get("project", inputs.projects[0].id)
        assert isinstance(pid, int)
        return Decision(
            Outcome.AUTO,
            str(self.change.get("version", self.version)),
            inputs.as_of + int(bool(self.change.get("late"))),
            project_id=pid,
            candidates=(Candidate(pid, 1.0, ()),),
        )


def test_replay_runs_the_engine(s: Session) -> None:
    pid = registry.add(s, ProjectChange(name="P"), 1)
    files = [arrive(s, "C:\\D\\b"), arrive(s, "C:\\D\\a")]
    got = list(replay(Fake(), cases(s, files, idle_threshold_ms=IDLE)))
    assert [r.case.file for r in got] == files
    assert {r.decision.project_id for r in got} == {pid}
    assert s.scalar(select(FileRow.id).where(FileRow.public_id == files[0])) is not None


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"flaky": True}, "two answers"),
        ({"version": "other"}, "signed"),
        ({"late": True}, "context_as_of"),
        ({"project": 99}, "unregistered"),
    ],
)
def test_untrustworthy_engine_stops_the_replay(
    s: Session, change: dict[str, object], message: str
) -> None:
    registry.add(s, ProjectChange(name="P"), 1)
    with pytest.raises(ReplayError, match=message):
        list(replay(Fake(**change), [one(s, arrive(s))]))


def test_unknown_file_is_an_error_not_a_gap(s: Session) -> None:
    with pytest.raises(ReplayError, match="not in this database"):
        list(cases(s, ["nope"], idle_threshold_ms=IDLE))
