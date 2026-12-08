"""M3.3: branch and address of a repository, and what is kept about them."""

from __future__ import annotations

import io
import shutil
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from magnet.cli import main
from magnet.core.clock import FakeClock, SystemClock
from magnet.core.config import load_settings
from magnet.core.errors import DatabaseError
from magnet.database import migrate
from magnet.database.lock import WriteLock
from magnet.database.models import ProjectAliasRow, RepositoryRow
from magnet.database.write_queue import WriteQueue
from magnet.engine import commands
from magnet.projects import git, registry
from magnet.projects.git import GitInfo, clean_remote
from magnet.projects.registry import ProjectChange, ProjectError
from magnet.projects.repositories import FoundRepository, RepositoryScan, scan, store

APP = "https://github.com/me/app"


@pytest.mark.parametrize(
    ("url", "clean"),
    [
        ("https://github.com/me/app.git", APP),
        ("https://me:ghp_secret@GitHub.com/me/app/", APP),
        ("https://token@github.com/me/app.git?x=secret#y", APP),
        ("git@github.com:me/app.git", APP),
        ("github.com:me/app", APP),
        ("ssh://git@github.com:22/me/app.git", APP),
        ("http://git.local:3000/me/App", "https://git.local:3000/me/App"),
        ("https://github.com/", None),
        ("git@github.com:", None),
        ("C:\\repos\\app", None),
        ("C:/repos/app.git", None),
        ("../app.git", None),
        ("file:///C:/repos/app", None),
        ("\\\\server\\app.git", None),
        ("work:me/app", None),
        ("https://[bad/me/app", None),
        ("", None),
    ],
)
def test_clean_remote(url: str, clean: str | None) -> None:
    assert clean_remote(url) == clean


def repo(path: Path, url: str | None = None, head: str = "ref: refs/heads/main\n") -> Path:
    (path / ".git").mkdir(parents=True, exist_ok=True)
    (path / ".git" / "HEAD").write_text(head)
    remote = "" if url is None else f'[remote "origin"]\n\turl = {url}\n'
    (path / ".git" / "config").write_text(f"[core]\n\tbare = false\n{remote}")
    return path


def test_read(tmp_path: Path) -> None:
    assert git.read(str(repo(tmp_path / "a", "git@github.com:me/app.git"))) == GitInfo("main", APP)
    assert git.read(str(repo(tmp_path / "b", head="ref: refs/heads/feat/x"))) == GitInfo("feat/x")
    assert git.read(str(repo(tmp_path / "c", head="3f2a" * 10))) == GitInfo()
    assert git.read(str(tmp_path)) == GitInfo()


@pytest.mark.parametrize(
    "config",
    [
        '[remote "fork"]\nurl = https://x.org/o/f\n[remote "origin"]\nfetch = +refs\nurl = {}\n',
        '[branch "main"]\nurl = https://x.org/no\n[REMOTE "upstream"] URL = "{}" # mine\n',
        '[remote "origin"]\r\n\turl = {} ; note\r\n\turl = https://x.org/second\r\n',
        '[remote "origin"]\npushurl = https://x.org/push\nurl={}\n',
    ],
)
def test_config_formats(tmp_path: Path, config: str) -> None:
    repo(tmp_path)
    (tmp_path / ".git" / "config").write_bytes(config.format(APP).encode())
    assert git.read(str(tmp_path)).remote_url == APP


def test_submodule_and_worktree(tmp_path: Path) -> None:
    main_git = repo(tmp_path / "main", APP) / ".git"
    sub, tree = tmp_path / "main" / "sub", tmp_path / "tree"
    shutil.copytree(
        repo(tmp_path / "tmp", "https://x.org/o/sub") / ".git", main_git / "modules/sub"
    )
    sub.mkdir()
    (sub / ".git").write_text("gitdir: ../.git/modules/sub\n")
    assert git.read(str(sub)).remote_url == "https://x.org/o/sub"

    (main_git / "worktrees" / "tree").mkdir(parents=True)
    (main_git / "worktrees" / "tree" / "HEAD").write_text("ref: refs/heads/fix\n")
    (main_git / "worktrees" / "tree" / "commondir").write_text("../..\n")
    tree.mkdir()
    (tree / ".git").write_text(f"gitdir: {(main_git / 'worktrees' / 'tree').as_posix()}\n")
    assert git.read(str(tree)) == GitInfo("fix", APP)


@pytest.mark.parametrize("target", ["//server/share/x", "\\\\server\\share\\x", "", "a\0b"])
def test_never_follows_to_the_network(tmp_path: Path, target: str) -> None:
    (tmp_path / ".git").write_text(f"gitdir: {target}")
    assert git.read(str(tmp_path)) == GitInfo()


# ------------------------------------------------------------------ scan and store


@pytest.fixture
def s(engine: Engine) -> Iterator[Session]:
    with Session(engine) as session:
        yield session


def aliases(s: Session, project: int) -> list[tuple[str, str]]:
    rows = s.scalars(select(ProjectAliasRow).where(ProjectAliasRow.project_id == project))
    return sorted((a.value, a.source.value) for a in rows)


def add(s: Session, name: str, *folders: Path | str) -> int:
    return registry.add(s, ProjectChange(name=name, add_paths=[(str(f), None) for f in folders]), 1)


def test_only_the_projects_own_folders_give_an_alias(s: Session, tmp_path: Path) -> None:
    app = repo(tmp_path / "App", "https://u:secret@github.com/me/app.git")
    design = repo(tmp_path / "design", "https://github.com/me/design")
    repo(app / "vendor" / "lib", "https://github.com/other/lib")
    other = repo(app / "other", "https://github.com/me/other")
    p, q = add(s, "App", app, design), add(s, "Other", other)
    registered = {str(app): p, str(design): p, str(other): q}
    found, unreadable = scan(registered, [p, q])
    store(s, found)
    assert unreadable == set()
    assert aliases(s, p) == [(APP, "discovered"), ("https://github.com/me/design", "discovered")]
    assert aliases(s, q) == [("https://github.com/me/other", "discovered")]
    rows = s.scalars(select(RepositoryRow)).all()
    assert {(r.project_id, r.remote_url) for r in rows} == {
        (p, APP),
        (p, "https://github.com/me/design"),
        (p, "https://github.com/other/lib"),
        (q, "https://github.com/me/other"),
    }


def one(project: int, url: str | None, path: str = "C:\\p") -> RepositoryScan:
    return RepositoryScan({str(project): [FoundRepository(path, url)]})


def test_the_users_choice_wins(s: Session) -> None:
    p = add(s, "P", "C:\\P")
    store(s, one(p, APP))
    registry.edit(s, "P", ProjectChange(remove_aliases=["git@github.com:me/app.git"]), 2)
    store(s, one(p, APP))
    assert aliases(s, p) == []  # removed by hand: does not come back

    new = "https://github.com/me/new"
    store(s, one(p, new))
    store(s, one(p, new))
    assert aliases(s, p) == [(new, "discovered")]
    store(s, one(p, APP))
    assert aliases(s, p) == [(APP, "discovered")]  # the old address is gone with the repository
    registry.edit(s, "P", ProjectChange(add_aliases=["github.com/me/app"]), 3)
    store(s, RepositoryScan({str(p): []}))
    assert aliases(s, p) == [(APP, "user")] and s.scalars(select(RepositoryRow)).all() == []


def test_repository_moves_to_another_project(s: Session) -> None:
    p, q = add(s, "P", "C:\\P"), add(s, "Q", "C:\\P\\sub")
    store(s, one(p, APP, "C:\\P\\sub"))
    store(s, one(q, APP, "C:\\P\\sub"))
    assert [r.project_id for r in s.scalars(select(RepositoryRow))] == [q]
    assert aliases(s, p) == [] and aliases(s, q) == [(APP, "discovered")]


def test_missing_folder_changes_nothing(s: Session, tmp_path: Path) -> None:
    gone = tmp_path / "gone"
    p = add(s, "P", gone)
    found, unreadable = scan({str(gone): p}, [p])
    assert found.projects == {} and unreadable == {p}


def test_alias_typed_with_a_token_is_stored_without(s: Session) -> None:
    p = add(s, "P")
    registry.edit(s, "P", ProjectChange(add_aliases=["https://me:secret@github.com/me/app"]), 2)
    assert aliases(s, p) == [(APP, "user")]
    with pytest.raises(ProjectError, match="not the address"):
        registry.edit(s, "P", ProjectChange(add_aliases=["https://me:secret@github.com"]), 2)


# ------------------------------------------------------------------ commands


def run(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    return main(["project", *argv], out, err), out.getvalue(), err.getvalue()


def test_add_and_refresh(tmp_path: Path) -> None:
    app = repo(tmp_path / "app", APP)
    assert f"{APP}  (remote_url)" in run("add", "App", "--path", str(app))[1]
    repo(app, "https://github.com/me/renamed")
    code, out, err = run("refresh")
    assert (code, err) == (0, "") and "me/renamed" in out and APP not in out
    shutil.rmtree(app)
    code, out, _ = run("refresh")
    assert code == 0 and "cannot be read now" in out and "me/renamed" in out


def test_through_the_running_engine(engine: Engine, migrated_db: Path) -> None:
    with Session(engine) as s, s.begin():
        p = add(s, "P", "C:\\p")
    settings = load_settings().model_copy(update={"data_dir": migrated_db.parent})
    queue = WriteQueue(engine)
    queue.start()
    inbox = commands.CommandInbox(settings.data_dir, queue, FakeClock(5))
    stop = threading.Event()

    def serve() -> None:
        while not stop.wait(0.02):
            inbox.process()

    thread = threading.Thread(target=serve)
    thread.start()
    try:
        with WriteLock(settings.data_dir):
            commands.submit(settings, SystemClock(), "project_repositories", one(p, APP))
    finally:
        stop.set()
        thread.join()
        queue.stop()
    with Session(engine) as s:
        assert aliases(s, p) == [(APP, "discovered")]


def test_older_running_engine(tmp_path: Path, isolated_env: Path) -> None:
    """An engine started before the update cannot store repositories: say so."""
    settings = load_settings()
    migrate.upgrade(settings.db_path, "0005")
    with WriteLock(settings.data_dir), pytest.raises(DatabaseError, match="older version"):
        commands.submit(
            settings, SystemClock(), "project_repositories", one(1, APP), needs_revision="0006"
        )
