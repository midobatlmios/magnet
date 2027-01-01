"""M2.0b: project registry, `magnet project …`, and files.in_project_path (D1a)."""

from __future__ import annotations

import io
import json
import os
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from magnet.cli import main
from magnet.core.clock import FakeClock, SystemClock
from magnet.core.config import load_settings
from magnet.core.errors import DatabaseError, MagnetError
from magnet.database.lock import WriteLock
from magnet.database.models import FileEventSource, FileEventType, FileRow
from magnet.database.repositories import files as files_repo
from magnet.database.write_queue import WriteQueue
from magnet.engine import commands
from magnet.projects import registry
from magnet.projects.registry import ProjectChange, ProjectError, parse_alias

DESK = "C:\\Users\\x\\Desktop"


def run(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = main(["project", *argv], out=out, err=err)
    return code, out.getvalue(), err.getvalue()


@pytest.fixture
def s(engine: Engine) -> Iterator[Session]:
    with Session(engine) as session:
        yield session


# ------------------------------------------------------------------ CLI


def test_add_list_edit(tmp_path: Path) -> None:
    main_dir, other = tmp_path / "Résistances", tmp_path / "docs"
    main_dir.mkdir()
    other.mkdir()
    assert "No projects yet" in run("list")[1]

    code, out, err = run("add", "TRM", "--path", str(main_dir), "--alias", "trm.ma", "--stage", "A")
    assert (code, err) == (0, "") and str(main_dir) in out and "trm.ma  (domain)" in out

    code, out, _ = run(
        "edit", "trm", "--name", "TRM Website", "--stage", "", "--add-path", str(other),
        "--primary", str(other), "--remove-alias", "trm.ma", "--add-alias", "TRM",
    )  # fmt: skip
    assert code == 0 and "TRM Website\n" in out
    assert f"{other}  (main)" in out and "trm.ma" not in out and "TRM  (abbreviation)" in out

    assert run("edit", "1", "--archive")[0] == 0
    assert "No projects yet" in run("list")[1] and "archived" in run("list", "--all")[1]


def test_refused_requests_change_nothing(tmp_path: Path) -> None:
    a = tmp_path / "a"
    a.mkdir()
    assert run("add", "One", "--path", str(a))[0] == 0
    before = run("list")[1]
    for argv, message in [
        (("add", "ONE"), "already a project"),
        (("add", " "), "cannot be empty"),
        (("add", "Two", "--path", str(a).upper()), "already belongs to 'One'"),
        (("add", "Two", "--path", str(tmp_path / "nope")), "no such folder"),
        (("add", "Two", "--path", tmp_path.anchor), "use a"),
        (("edit", "Two", "--stage", "x"), "no project named"),
        (("edit", "One"), "nothing to change"),
        (("edit", "One", "--stage", "ok", "--remove-alias", "zz"), "has no alias"),
    ]:
        code, _, err = run(*argv)
        assert code == 1 and message in err, (argv, err)
    assert run("list")[1] == before  # the failed edit did not keep its stage


def test_watched_folder_cannot_be_a_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Desktop holds the projects; it must never become one."""
    desktop = tmp_path / "Desktop"
    (desktop / "app").mkdir(parents=True)
    monkeypatch.setattr("magnet.projects.cli._watched", lambda _s: [str(desktop)])
    for folder in (desktop, tmp_path):
        assert "contains the watched folder" in run("add", "X", "--path", str(folder))[2]
    assert run("add", "X", "--path", str(desktop / "app"))[0] == 0


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("github.com/me/app", "remote_url"),
        ("git@github.com:me/app.git", "remote_url"),
        ("https://x.org", "remote_url"),
        ("trm.ma", "domain"),
        ("STM", "abbreviation"),
        ("Smart Task Manager", "name"),
        ("name:node.js", "name"),
        ("token:stm-api", "token"),
    ],
)
def test_alias_kinds(text: str, kind: str) -> None:
    got = parse_alias(text)
    assert got[0].value == kind and not got[1].startswith(f"{kind}:")


# ------------------------------------------------------------------ in_project_path


def arrive(s: Session, path: str, **kw: object) -> None:
    facts = files_repo.FileFacts(path=path, ts=1, **kw)  # type: ignore[arg-type]
    files_repo.record_present(s, facts, FileEventType.CREATED, FileEventSource.WATCHER)


def inside(s: Session) -> set[str]:
    return set(s.scalars(select(FileRow.original_name).where(FileRow.in_project_path)))


def test_in_project_path_follows_folders_and_arrival(s: Session) -> None:
    arrive(s, f"{DESK}\\École\\in.txt")
    arrive(s, f"{DESK}\\École 2\\sibling.txt")
    arrive(s, f"{DESK}\\loose.txt", volume_serial=1, file_id_128=b"a" * 16)
    moved = files_repo.FileFacts(
        path=f"{DESK}\\École\\loose.txt", ts=2, volume_serial=1, file_id_128=b"a" * 16
    )
    files_repo.record_moved(s, f"{DESK}\\loose.txt", moved, FileEventSource.WATCHER)
    assert inside(s) == set()

    folder = f"{DESK}\\ÉCOLE"
    registry.add(s, ProjectChange(name="P", add_paths=[(folder, None)]), 1)
    assert inside(s) == {"in.txt"}  # not the sibling folder, not the file moved in later

    arrive(s, f"{DESK}\\école\\sub\\new.txt")  # live arrivals are marked the same way
    arrive(s, f"{DESK}\\École 2\\new2.txt")
    assert inside(s) == {"in.txt", "new.txt"}
    assert files_repo.refresh_in_project_path(s) == 0  # both ways agree

    registry.edit(s, "P", ProjectChange(remove_paths=[folder]), 2)
    assert inside(s) == set()


def test_removing_main_folder_promotes_another(s: Session) -> None:
    registry.add(s, ProjectChange(name="P", add_paths=[("C:\\1", None), ("C:\\2", None)]), 1)
    registry.edit(s, "P", ProjectChange(remove_paths=["C:\\1"]), 2)
    registry.edit(s, "P", ProjectChange(add_paths=[("C:\\3", None)]), 3)
    assert registry.list_projects(s)[0].paths == ["C:\\2", "C:\\3"]


# ------------------------------------------------------------------ through the engine


def test_command_goes_through_the_running_engine(engine: Engine, tmp_path: Path) -> None:
    settings = load_settings(data_dir=tmp_path / "data")
    stop = threading.Event()
    with WriteLock(settings.data_dir), WriteQueue(engine) as queue:
        inbox = commands.CommandInbox(settings.data_dir, queue, FakeClock(5))

        def housekeeping() -> None:
            while not stop.wait(0.02):
                inbox.process()

        t = threading.Thread(target=housekeeping)
        t.start()
        try:
            change = ProjectChange(name="Étude", add_paths=[("C:\\1", 7)])
            new_id = commands.submit(settings, SystemClock(), "project_add", change)
            with pytest.raises(MagnetError, match="already a project"):
                commands.submit(settings, SystemClock(), "project_add", ProjectChange(name="étude"))
        finally:
            stop.set()
            t.join()
    with Session(engine) as s:
        (p,) = registry.list_projects(s)
        assert (p.id, p.name, p.paths) == (new_id, "Étude", ["C:\\1"])
    assert list((settings.data_dir / "commands").iterdir()) == []


def test_silent_engine_means_nothing_changed(tmp_path: Path) -> None:
    settings = load_settings(data_dir=tmp_path / "data")
    with (
        WriteLock(settings.data_dir),
        pytest.raises(DatabaseError, match="nothing was changed"),
    ):
        commands.submit(
            settings, SystemClock(), "project_add", ProjectChange(name="x"), claim_timeout_s=0.1
        )
    assert list((settings.data_dir / "commands").iterdir()) == []  # taken back


def test_the_cli_waits_as_long_as_the_engine_makes_progress(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(commands, "ANSWER_TIMEOUT_S", 0.6)
    settings = load_settings(data_dir=tmp_path / "data")
    folder = settings.data_dir / "commands"

    def engine(steps: int, answer: bool) -> None:
        while not (waiting := list(folder.glob("*.json"))):
            time.sleep(0.01)
        claimed = waiting[0].rename(waiting[0].with_suffix(".claimed"))
        for _ in range(steps):
            time.sleep(0.2)
            os.utime(claimed)
        if answer:
            claimed.with_suffix(".tmp").write_text('{"id": 7}', "utf-8")
            claimed.with_suffix(".tmp").replace(claimed.with_suffix(".answer"))  # as the engine
            claimed.unlink()

    def ask(steps: int, *, answer: bool) -> int:
        other = threading.Thread(target=engine, args=(steps, answer))
        other.start()
        try:
            return commands.submit(settings, SystemClock(), "reattribute", {})
        finally:
            other.join()

    with WriteLock(settings.data_dir):
        folder.mkdir(parents=True)
        assert ask(6, answer=True) == 7  # 1.2 s of work, twice the limit for one step
        with pytest.raises(DatabaseError, match="no answer from the engine"):
            ask(0, answer=False)
        # That one was never finished: the next command says what the matter is.
        with pytest.raises(DatabaseError, match="busy with another command; nothing was changed"):
            commands.submit(settings, SystemClock(), "project_add", {}, claim_timeout_s=0.1)
    assert [p.suffix for p in folder.iterdir()] == [".claimed"]


def test_old_and_broken_requests(engine: Engine, tmp_path: Path) -> None:
    folder = tmp_path / "commands"
    folder.mkdir()
    old = folder / "old.json"
    old.write_text(json.dumps({"op": "project_add", "change": {"name": "late"}}), "utf-8")
    os.utime(old, (1, 1))
    (folder / "bad.json").write_text("{", "utf-8")
    with WriteQueue(engine) as queue:
        commands.CommandInbox(tmp_path, queue, FakeClock(5)).process()
    assert [p.name for p in folder.iterdir()] == ["bad.answer"]
    with Session(engine) as s, pytest.raises(ProjectError):
        registry.find(s, "late")
