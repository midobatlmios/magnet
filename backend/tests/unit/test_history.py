"""M4.6: what happened in a project, with small changes collapsed."""

from __future__ import annotations

import io
import shutil
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.orm import Session

from magnet.cli import main
from magnet.core.clock import FakeClock, datetime_to_ms
from magnet.core.observations import ContextEvent
from magnet.database import migrate
from magnet.database.engine import create_db_engine
from magnet.database.models import (
    ActivitySessionRow,
    AttributionOutcome,
    ContextLogRow,
    FileEventRow,
    FileEventSource,
    FileEventType,
    OriginSource,
    ReviewVerdict,
    ReviewVia,
    SessionEndReason,
    SessionProjectRow,
)
from magnet.database.repositories import attributions
from magnet.database.repositories import files as repo
from magnet.database.repositories.files import FileFacts, OriginData
from magnet.engine.inputs import load_projects
from magnet.projects import registry
from magnet.projects.merge import merge
from magnet.projects.registry import ProjectChange
from magnet.search import index
from magnet.search.history import MIN_SESSION_MS, Entry, History, Kind, history
from magnet.search.parser import app_name
from magnet.sessions.manager import refresh, resolver_for

MIN = 60_000
HOUR = 60 * MIN
FOLDER = r"C:\work\tasks"
DOWNLOADS = r"C:\Users\sam\Downloads"
CREATED, MODIFIED, MOVED, DELETED = (
    FileEventType.CREATED,
    FileEventType.MODIFIED,
    FileEventType.MOVED,
    FileEventType.DELETED,
)


def local(hour: int, minute: int = 0, day: int = 21) -> int:
    return datetime_to_ms(datetime(2026, 12, day, hour, minute).astimezone())


T = local(9)
NOW = local(18, day=22)


@pytest.fixture
def db(isolated_env: Path, migrated_db: Path) -> Path:
    path = isolated_env / "Magnet" / "magnet.db"
    path.parent.mkdir()
    shutil.copyfile(migrated_db, path)
    return path


@pytest.fixture
def s(db: Path) -> Iterator[Session]:
    engine = create_db_engine(db)
    with Session(engine) as session:
        yield session
    engine.dispose()


@pytest.fixture
def stm(s: Session) -> int:
    change = ProjectChange(name="Smart Task Manager", add_paths=[(FOLDER, None)])
    return registry.add(s, change, 1)


def file(
    s: Session, name: str, ts: int, *origins: OriginData, folder: str = FOLDER, **facts: Any
) -> int:
    new = FileFacts(path=rf"{folder}\{name}", ts=ts, origins=origins, **facts)
    file_id = repo.record_present(s, new, CREATED, FileEventSource.WATCHER)
    index.update(s, file_id)
    return file_id


def event(s: Session, file_id: int, kind: FileEventType, ts: int, name: str = "x") -> None:
    path = rf"{FOLDER}\{name}"
    old = path if kind in (MOVED, DELETED) else None
    new = None if kind is DELETED else path
    s.add(
        FileEventRow(
            file_id=file_id,
            event_type=kind,
            ts=ts,
            old_path=old,
            new_path=new,
            source=FileEventSource.WATCHER,
        )
    )
    s.flush()


def window(s: Session, ts: int, app: str | None, title: str | None) -> None:
    s.add(
        ContextLogRow(
            ts=ts,
            event=ContextEvent.FOREGROUND if app else ContextEvent.ENGINE_START,
            process_name=app,
            window_title=title,
        )
    )
    s.flush()


def decide(s: Session, file_id: int, project_id: int | None, score: float = 0.84) -> int:
    decision = attributions.NewAttribution(
        file_id=file_id,
        outcome=AttributionOutcome.AUTO if project_id else AttributionOutcome.UNSURE,
        project_id=project_id,
        score=score,
        margin=0.0,
        candidates_json="{}",
        checks_json=None,
        engine_version="test-1",
        context_as_of=1,
        learned_as_of=None,
        decided_at=1,
        has_titles=False,
    )
    return attributions.add(s, decision)


def work(s: Session, project_id: int, start: int, minutes: float, share: float = 1.0) -> int:
    row = ActivitySessionRow(
        started_at=start, ended_at=start + int(minutes * MIN), end_reason=SessionEndReason.IDLE
    )
    s.add(row)
    s.flush()
    s.add(SessionProjectRow(session_id=row.id, project_id=project_id, share=share, confidence=0.9))
    s.flush()
    return row.id


def of(s: Session, project_id: int, since: int = 0, until: int = NOW) -> History:
    return history(s, project_id, since, until)


def lines(s: Session, project_id: int) -> list[str]:
    return [str(e) for e in of(s, project_id).entries]


def zone(host: str) -> OriginData:
    return OriginData(OriginSource.ZONE_IDENTIFIER, zone_id=3, host_url=f"https://{host}/x")


# ------------------------------------------------------------------ the example of the spec


def test_the_example_of_the_spec(s: Session, stm: int) -> None:
    window(s, T, "Code.exe", "TaskController.java - tasks - Visual Studio Code")
    controller = file(s, "TaskController.java", local(8), baseline=True)
    work(s, stm, local(9, 15), 200)
    event(s, controller, MODIFIED, local(9, 32), "TaskController.java")
    pdf = file(s, "api-reference.pdf", local(10, 5), zone("docs.example.com"), folder=DOWNLOADS)
    decide(s, pdf, stm)
    captured = OriginData(OriginSource.SCREENSHOT, raw={"process_name": "Code.exe"})
    decide(s, file(s, "shot.png", local(10, 40), captured, folder=DOWNLOADS), stm, 0.78)
    window(s, local(12), "Photoshop.exe", "logo.psd")
    logo = decide(s, file(s, "logo.png", local(12, 10), folder=DOWNLOADS), None)
    attributions.review(s, logo, ReviewVerdict.INCORRECT, stm, ReviewVia.INBOX, NOW)
    found = of(s, stm)
    assert [(e.start, str(e)) for e in found.entries] == [
        (local(9, 15), "Session started: VS Code"),
        (local(9, 32), "Modified TaskController.java"),
        (local(10, 5), "Downloaded api-reference.pdf from docs.example.com (auto, 0.84)"),
        (local(10, 40), "Screenshot shot.png of VS Code (auto, 0.78)"),
        (local(12, 10), "New file logo.png with Photoshop in front (you said so)"),
    ]
    assert found.project == "Smart Task Manager"
    assert found.last_activity == local(12, 35)  # the end of the session
    session, _, download, *_ = found.entries
    assert session.session_id is not None and session.file_ids == ()
    assert download.file_ids == (pdf,)  # what the entry comes from


# ------------------------------------------------------------------ collapsing


def test_many_saves_are_one_entry(s: Session, stm: int) -> None:
    a = file(s, "a.py", T, baseline=True)
    b = file(s, "b.py", T, baseline=True)
    for i in range(40):
        event(s, a, MODIFIED, T + i * MIN, "a.py")
    event(s, b, MODIFIED, T + 40 * MIN, "b.py")
    (entry,) = of(s, stm).entries
    assert str(entry) == "Modified 2 files: a.py and b.py (41 saves)"
    assert (entry.start, entry.end, entry.times) == (T, T + 40 * MIN, 41)
    assert entry.file_ids == (a, b)


def test_changes_of_different_kinds_do_not_break_each_other(s: Session, stm: int) -> None:
    a = file(s, "a.py", T, baseline=True)
    for i in range(3):  # an editor that writes a new file each time
        event(s, a, MODIFIED, T + 3 * i, "a.py")
        temporary = file(s, f"t{i}.tmp", T + 3 * i + 1)
        event(s, temporary, DELETED, T + 3 * i + 2, f"t{i}.tmp")
    assert lines(s, stm) == [
        "Modified a.py (3 saves)",
        "Added 3 files: t0.tmp, t1.tmp and t2.tmp",
        "Deleted 3 files: t0.tmp, t1.tmp and t2.tmp",
    ]


def test_another_entry_or_a_long_pause_starts_a_new_one(s: Session, stm: int) -> None:
    a = file(s, "a.py", T, baseline=True)
    for minutes in (0, 60, 70, 131):
        event(s, a, MODIFIED, T + minutes * MIN, "a.py")
    decide(s, file(s, "b.pdf", T + 65 * MIN, zone("x.org"), folder=DOWNLOADS), stm)
    assert [((e.start - T) // MIN, e.kind, e.times) for e in of(s, stm).entries] == [
        (0, Kind.MODIFIED, 2),  # 60 minutes apart is still one
        (65, Kind.DOWNLOAD, 1),
        (70, Kind.MODIFIED, 1),
        (131, Kind.MODIFIED, 1),  # 61 minutes is not
    ]


def test_long_lists_are_cut_and_a_renamed_file_has_its_new_name(s: Session, stm: int) -> None:
    for i in range(5):
        file(s, f"{i}.txt", T + i)
    f = file(s, "old.txt", T, baseline=True)
    event(s, f, MOVED, T + 10, "new.txt")
    event(s, f, MOVED, T + 11, "newest.txt")
    added, moved = of(s, stm).entries
    assert str(added) == "Added 5 files: 0.txt, 1.txt, 2.txt and 2 more"
    assert len(added.names) == 5
    assert str(moved) == "Moved or renamed newest.txt"


# ------------------------------------------------------------------ which files


def test_files_that_were_there_before_magnet_were_not_added(s: Session, stm: int) -> None:
    file(s, "old.py", T, baseline=True)
    assert of(s, stm) == History("Smart Task Manager", (), None)


def test_what_tools_write_for_themselves_is_left_out(s: Session, stm: int) -> None:
    file(s, "cache.0.db", T + HOUR, folder=rf"{FOLDER}\.Mypy_Cache\3.12")
    file(s, "ci.yml", T, folder=rf"{FOLDER}\.github\workflows")
    file(s, "redis.py", T, folder=rf"{FOLDER}\src\cache")
    file(s, "own.txt", T, folder=rf"{FOLDER}\xmypy_cache")  # "_" is not "any character"
    found = of(s, stm)
    assert [str(e) for e in found.entries] == ["Added 3 files: ci.yml, redis.py and own.txt"]
    assert found.last_activity == T


def test_a_second_record_of_a_known_file_is_not_another_arrival(s: Session, stm: int) -> None:
    f = file(s, "a.py", T)
    event(s, f, CREATED, T + 5, "a.py")
    assert [e.start for e in of(s, stm).entries] == [T]


def test_downloads_into_the_folder_and_other_projects(s: Session, stm: int) -> None:
    other = registry.add(s, ProjectChange(name="Other"), 1)
    file(s, "lib.zip", T, zone("x.org"))  # nobody had to decide
    decide(s, file(s, "theirs.txt", T), other)  # in this folder, but not of this project
    decide(s, file(s, "unsure.txt", T, folder=DOWNLOADS), None)
    assert lines(s, stm) == ["Downloaded lib.zip from x.org"]
    assert lines(s, other) == ["New file theirs.txt (auto, 0.84)"]


def test_a_merged_project_brings_its_history(s: Session, stm: int) -> None:
    old = registry.add(s, ProjectChange(name="Old"), 1)
    decide(s, file(s, "a.pdf", T + HOUR, folder=DOWNLOADS), old)
    work(s, old, T, 10)
    merge(s, old, stm, NOW)
    s.flush()
    found = of(s, stm)
    assert [e.kind for e in found.entries] == [Kind.SESSION, Kind.NEW]
    assert found.project == "Smart Task Manager"


# ------------------------------------------------------------------ sessions


def test_a_glance_is_not_a_session(s: Session, stm: int) -> None:
    work(s, stm, T, 100, share=0.009)
    assert of(s, stm) == History("Smart Task Manager", (), None)
    kept = work(s, stm, T + 2 * HOUR, 100, share=0.01)
    assert [e.session_id for e in of(s, stm).entries] == [kept]
    assert MIN_SESSION_MS == MIN


def test_the_apps_of_a_session_are_those_showing_the_project(s: Session, stm: int) -> None:
    code, other = "a.py - tasks - Visual Studio Code", "b.py - elsewhere - Visual Studio Code"
    window(s, T - HOUR, "Code.exe", code)  # still in front when the session starts
    window(s, T + 1 * MIN, "explorer.exe", FOLDER)
    window(s, T + 30 * MIN, "Spotify.exe", "music")
    window(s, T + 40 * MIN, "Code.exe", other)
    window(s, T + 50 * MIN, "Code.exe", None)  # its title has expired
    work(s, stm, T, 60)
    (entry,) = of(s, stm).entries
    assert entry.apps == ("explorer", "vs code")  # most used first
    assert str(entry) == "Session started: Explorer and VS Code"


def test_nothing_is_known_from_before_the_engine_started(s: Session, stm: int) -> None:
    window(s, T - HOUR, "Code.exe", "a.py - tasks - Visual Studio Code")
    window(s, T, None, None)
    work(s, stm, T, 60)
    assert lines(s, stm) == ["Session started"]


def test_an_open_session_and_the_sessions_of_the_engine(s: Session, stm: int) -> None:
    window(s, T, "Code.exe", "a.py - tasks - Visual Studio Code")
    refresh(s, NOW, settle_ms=0, resolver=resolver_for(load_projects(s)), full=True)
    found = of(s, stm)
    assert [(e.start, str(e)) for e in found.entries] == [(T, "Session started: VS Code")]
    assert found.last_activity == NOW


def test_only_the_period_but_the_last_activity_ever(s: Session, stm: int) -> None:
    f = file(s, "a.py", T, baseline=True)
    for ts in (T - 1, T, T + 9, T + 10):
        event(s, f, MODIFIED, ts, "a.py")
    work(s, stm, T - HOUR, 30)
    found = of(s, stm, since=T, until=T + 10)
    assert [(e.start, e.end) for e in found.entries] == [(T, T + 9)]
    assert of(s, stm, since=NOW - 1).last_activity == T + 10


def test_app_names() -> None:
    assert [app_name(p) for p in ("Code.exe", "WINWORD.EXE", "BizagiModeler.exe", "x.tmp")] == [
        "vs code",
        "word",
        "bizagimodeler",
        "x.tmp",
    ]
    assert str(Entry(Kind.SESSION, 1, 2)) == "Session started"


# ------------------------------------------------------------------ the command


def run(*args: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = main(["project", "history", *args], out=out, err=err)
    return code, out.getvalue(), err.getvalue()


@pytest.fixture(autouse=True)
def _today(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("magnet.search.history_cli.SystemClock", lambda: FakeClock(NOW))


def test_command_newest_day_first(s: Session, stm: int) -> None:
    f = file(s, "a\x1b.py", T, baseline=True)
    event(s, f, MODIFIED, local(9, 5), "a\x1b.py")
    event(s, f, MODIFIED, local(9, 30), "a\x1b.py")
    work(s, stm, local(9), 60)
    file(s, "b.py", local(10, day=22))
    s.commit()
    assert run("smart task manager") == (
        0,
        "Smart Task Manager\n"
        "Last activity: Tue 22 Dec 2026 10:00\n"
        "\n"
        "Tue 22 Dec 2026\n"
        "  10:00        Added b.py\n"
        "\n"
        "Mon 21 Dec 2026\n"
        "  09:00        Session started\n"
        "  09:05-09:30  Modified a .py (2 saves)\n",
        "",
    )
    assert "Mon 21" not in run("1", "--days", "1")[1]


def test_command_without_entries(s: Session, stm: int) -> None:
    s.commit()
    assert run("1")[1] == "Smart Task Manager\nNothing is known about it yet.\n"
    file(s, "a.py", local(9, day=1))
    s.commit()
    out = run("1")[1]
    assert "Last activity: Tue 01 Dec 2026 09:00" in out
    assert out.endswith("Nothing in the last 7 days. To look further back: --days N\n")
    assert "Nothing today." in run("1", "--days", "1")[1]
    assert "Added a.py" in run("1", "--days", "22")[1]


def test_command_problems(s: Session, db: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, _, err = run("nobody")
    assert code == 1 and "no project named 'nobody'" in err
    with pytest.raises(SystemExit):
        main(["project", "history", "x", "--days", "0"])
    assert "from 1 to 3650" in capsys.readouterr().err
    s.close()
    migrate.downgrade(db, "0009")
    code, _, err = run("nobody")
    assert code == 1 and "restart the engine" in err


def test_command_without_a_database() -> None:
    assert "No database yet" in run("x")[1]
