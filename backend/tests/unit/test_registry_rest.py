"""M3.4: search folders, ignored folders, accepting proposals, merging projects."""

from __future__ import annotations

import io
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from magnet.cli import build_parser, main
from magnet.core.clock import FakeClock
from magnet.core.config import load_settings
from magnet.core.errors import MagnetError
from magnet.database import migrate
from magnet.database.lock import WriteLock
from magnet.database.models import (
    FileEventSource,
    FileEventType,
    FileRow,
    ProjectPathRow,
    ProjectRow,
    RepositoryRow,
)
from magnet.database.repositories import files as files_repo
from magnet.evaluation.evaluate import InboxEngine, evaluate
from magnet.evaluation.label_cli import Labeller
from magnet.evaluation.labels import Label, LabelStore
from magnet.projects import cli as project_cli
from magnet.projects import registry
from magnet.projects.merge import merge, merged
from magnet.projects.registry import ProjectChange, ProjectError
from magnet.projects.repositories import FoundRepository, RepositoryScan, store


def run(*argv: str, answers: tuple[str, ...] | None = None) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    if answers is None:
        return main(["project", *argv], out, err), out.getvalue(), err.getvalue()
    feed = iter(answers)

    def ask(_prompt: str) -> str:
        try:
            return next(feed)
        except StopIteration:
            raise EOFError from None

    args = build_parser().parse_args(["project", *argv])
    return project_cli.run(args, load_settings(), out, ask), out.getvalue(), ""


@pytest.fixture
def desk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "Desktop"
    for name in ("alpha", "beta", "gamma"):
        (root / name).mkdir(parents=True)
        (root / name / "go.mod").touch()
    monkeypatch.setattr(project_cli, "_watched", lambda _settings: [str(root)])
    return root


# ------------------------------------------------------------------ search and ignored folders


def test_roots(desk: Path) -> None:
    assert "No search folders" in run("root", "list")[1]
    assert "which folder?" in run("discover")[2]
    assert "(4 levels)" in run("root", "add", str(desk))[1]
    _, out, _ = run("root", "add", str(desk).upper(), "--depth", "2")
    assert out.count("levels") == 1 and "(2 levels)" in out
    assert "alpha" in run("discover")[1]
    run("root", "add", str(desk / "alpha"))  # overlapping: alpha is a search folder now
    _, out, _ = run("discover")
    assert out.count("beta  (go.mod)") == 1 and "alpha  (" not in out
    assert "No search" not in run("root", "remove", str(desk / "alpha"))[1]
    assert "is not a search folder" in run("root", "remove", str(desk / "alpha"))[2]
    assert "no such folder" in run("root", "add", str(desk / "none"))[2]
    assert "whole drive" in run("root", "add", desk.anchor)[2]


def test_ignore(desk: Path) -> None:
    assert "No ignored folders" in run("ignore")[1]
    assert str(desk / "beta") in run("ignore", str(desk / "beta"))[1]
    assert run("ignore", str(desk / "BETA"))[1].count("Desktop") == 1
    _, out, _ = run("discover", str(desk))
    assert "alpha" in out and "beta" not in out
    assert "No ignored folders" in run("ignore", "--remove", str(desk / "beta"))[1]
    assert "is not ignored" in run("ignore", "--remove", str(desk / "beta"))[2]
    assert "beta" in run("discover", str(desk))[1]


def test_ask(desk: Path) -> None:
    run("add", "Taken")
    answers = ("x", "a", "taken", "a", "", "i", "")  # alpha: name taken, then default name
    _, out, _ = run("discover", str(desk), "--ask", answers=answers)
    assert "Not one of the choices" in out and "already a project named 'Taken'" in out
    listed = run("list")[1]
    assert "alpha" in listed and "beta" not in listed and "gamma" not in listed
    assert "beta" in run("ignore")[1]
    _, out, _ = run("discover", str(desk))
    assert "gamma  (go.mod)" in out and "alpha  (" not in out and "beta" not in out


@pytest.mark.parametrize("answers", [("q", "a", ""), ()])
def test_ask_stops(desk: Path, answers: tuple[str, ...]) -> None:
    _, out, _ = run("discover", str(desk), "--ask", answers=answers)
    assert "alpha" in out and "beta" not in out
    assert "No projects yet" in run("list")[1]


# ------------------------------------------------------------------ merge


@pytest.fixture
def s(engine: Engine) -> Iterator[Session]:
    with Session(engine) as session:
        yield session


def add(s: Session, name: str, *paths: str, aliases: tuple[str, ...] = ()) -> int:
    change = ProjectChange(
        name=name, add_paths=[(p, None) for p in paths], add_aliases=list(aliases)
    )
    return registry.add(s, change, 1)


def test_merge_moves_everything(s: Session) -> None:
    a = add(s, "Site", "C:\\site", aliases=("Client", "site.example"))
    b = add(s, "Old Site", "C:\\old", "C:\\older", aliases=("client", "old.example"))
    store(s, RepositoryScan({str(b): [FoundRepository("C:\\old", "https://x.org/o/old")]}))
    s.get_one(ProjectRow, b).last_activity_at = 9
    facts = files_repo.FileFacts(path="C:\\old\\x.pdf", ts=5)
    files_repo.record_present(s, facts, FileEventType.CREATED, FileEventSource.WATCHER)

    assert merge(s, b, a, 7) == a
    v = registry.view(s, s.get_one(ProjectRow, a))
    assert v.paths == ["C:\\site", "C:\\old", "C:\\older"]
    assert sorted(v.aliases) == [
        ("domain", "old.example"),
        ("domain", "site.example"),
        ("name", "Client"),
        ("name", "Old Site"),
        ("remote_url", "https://x.org/o/old"),
    ]
    assert s.scalars(select(RepositoryRow.project_id)).all() == [a]
    assert s.get_one(ProjectRow, a).last_activity_at == 9
    assert s.scalars(select(FileRow.in_project_path)).all() == [True]
    assert [p.name for p in registry.list_projects(s, archived=True)] == ["Site"]
    with pytest.raises(ProjectError, match="'Old Site' was merged into 'Site'"):
        registry.find(s, "old site")
    assert registry.find(s, str(add(s, "Old Site"))).name == "Old Site"  # the name is free again
    assert registry.find(s, "old site").id not in (a, b)


def test_merge_into_a_project_without_folder(s: Session) -> None:
    a, b = add(s, "A"), add(s, "B", "C:\\1", "C:\\2")
    merge(s, b, a, 1)
    rows = s.scalars(select(ProjectPathRow).order_by(ProjectPathRow.id))
    assert [(r.project_id, r.is_primary) for r in rows] == [(a, True), (a, False)]


def test_merge_twice_points_to_the_last_one(s: Session) -> None:
    a, b, c = add(s, "A"), add(s, "B"), add(s, "C")
    merge(s, a, b, 1)
    merge(s, b, c, 2)
    assert merged(s) == {a: c, b: c}


def test_merge_refuses(s: Session) -> None:
    a, b, c = add(s, "A"), add(s, "B"), add(s, "C")
    registry.edit(s, "C", ProjectChange(archived=True), 1)
    merge(s, b, a, 1)
    for source, into, message in (
        (a, a, "into itself"),
        (a, c, "archived"),
        (a, b, "does not exist"),
        (b, a, "does not exist"),
        (a, 99, "does not exist"),
    ):
        with pytest.raises(MagnetError, match=message):
            merge(s, source, into, 2)


def test_labels_follow_the_merge(s: Session, tmp_path: Path) -> None:
    a, b = add(s, "A"), add(s, "B")
    facts = files_repo.FileFacts(path="C:\\D\\x.pdf", ts=5)
    fid = files_repo.record_present(s, facts, FileEventType.CREATED, FileEventSource.WATCHER)
    file = s.get_one(FileRow, fid).public_id
    project = {i: s.get_one(ProjectRow, i).public_id for i in (a, b)}
    merge(s, b, a, 7)
    (judged,) = evaluate(s, InboxEngine(), {file: Label(project[b], 1)}, idle_threshold_ms=1).judged
    assert judged.project_id == a

    labels, out = LabelStore(tmp_path), io.StringIO()
    labels.set([file], project[b], 1)
    labels.set(["other"], project[a], 1)
    Labeller(s, labels, FakeClock(1), out=out).stats([])
    assert "   2  A" in out.getvalue() and "B" not in out.getvalue()


def test_merge_command(tmp_path: Path) -> None:
    (tmp_path / "old").mkdir()
    run("add", "New")
    run("add", "Old", "--path", str(tmp_path / "old"))
    _, out, _ = run("merge", "old", "new")
    assert "Nothing was changed" in out and "Old" in run("list")[1]
    _, out, _ = run("merge", "old", "new", "--yes")
    assert "'Old' is now part of" in out and str(tmp_path / "old") in out
    assert "was merged into 'New'" in run("edit", "old", "--stage", "x")[2]
    assert "into itself" in run("merge", "new", "new", "--yes")[2]


# ------------------------------------------------------------------ before the engine restarts


def test_with_an_engine_from_before_the_update(desk: Path) -> None:
    """Reading and labelling keep working; the new commands say what to do."""
    settings = load_settings()
    migrate.upgrade(settings.db_path)
    run("add", "A")
    run("add", "B")
    migrate.downgrade(settings.db_path, "0005")
    with WriteLock(settings.data_dir):
        assert "A" in run("list")[1] and "alpha" in run("discover", str(desk))[1]
        assert "restart" in run("discover")[2]
        for argv in (
            ("root", "add", str(desk)),
            ("ignore", str(desk / "alpha")),
            ("merge", "a", "b", "--yes"),
        ):
            assert "restart it" in run(*argv)[2]
        assert "restart it" in run("discover", str(desk), "--ask", answers=("i", "q"))[1]
