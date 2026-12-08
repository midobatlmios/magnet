"""M3.2: finding projects in a folder."""

from __future__ import annotations

import io
import os
import subprocess
from pathlib import Path

import pytest

from magnet.cli import main
from magnet.projects import cli as project_cli
from magnet.projects.discovery import Discovery, Repository, discover


@pytest.fixture
def root(tmp_path: Path) -> Path:
    path = tmp_path / "Desktop"
    path.mkdir()
    return path


def touch(path: Path, text: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def repo(path: Path) -> Path:
    touch(path / ".git" / "HEAD", "ref: refs/heads/main\n")
    return path


def names(found: Discovery) -> list[str]:
    return [p.name for p in found.proposals]


@pytest.mark.parametrize(
    "marker",
    [
        "package.json", "pyproject.toml", "Shop.sln", "pom.xml", "build.gradle",
        "Cargo.toml", "go.mod",
    ],
)  # fmt: skip
def test_marker_files(root: Path, marker: str) -> None:
    touch(root / "Résistances" / marker)
    touch(root / "letters" / "a.docx")
    (p,) = discover(str(root), {}).proposals
    assert (p.name, p.path, p.markers) == ("Résistances", str(root / "Résistances"), [marker])
    assert p.repositories == []


def test_repository(root: Path) -> None:
    repo(root / "app")
    touch(root / "app" / "package.json")
    (root / "empty" / ".git").mkdir(parents=True)  # not a repository
    touch(root / "odd" / ".git", "hello")
    (p,) = discover(str(root), {}).proposals
    assert p.markers == [".git", "package.json"]
    assert p.repositories == [Repository(str(root / "app"))]


def test_markers_inside_a_project_are_parts_of_it(root: Path) -> None:
    app = repo(root / "app")
    touch(app / "web" / "package.json")
    repo(app / "tools" / "nested")
    touch(app / "libs" / "sub" / ".git", "gitdir: ../../.git/modules/libs/sub\n")
    touch(app / "wt" / ".git", "gitdir: C:/x/app/.git/worktrees/wt\n")
    (p,) = discover(str(root), {}).proposals
    assert {(Path(r.path).name, r.is_submodule) for r in p.repositories} == {
        ("app", False), ("nested", False), ("sub", True), ("wt", False),
    }  # fmt: skip


def test_registered_projects_are_not_proposed_again(root: Path) -> None:
    app = repo(root / "App")
    inner = repo(app / "inner")
    own = repo(app / "own")
    touch(root / "new" / "go.mod")
    found = discover(str(root), {str(app).upper(): 1, str(own): 2})
    assert names(found) == ["new"]
    assert found.repositories == {
        1: [Repository(str(app)), Repository(str(inner))],
        2: [Repository(str(own))],  # registered separately
    }
    # scanning inside a registered project proposes nothing either
    inside = discover(str(app), {str(app): 1})
    assert names(inside) == [] and len(inside.repositories[1]) == 3


def test_folders_that_hold_others_are_never_proposed(tmp_path: Path, root: Path) -> None:
    touch(root / "package.json")  # a stray file on the Desktop
    touch(root / "a" / "package.json")
    touch(root / "work" / "package.json")
    registered = {str(repo(root / "work" / "client")): 1}
    touch(root / "work" / "other" / "go.mod")
    assert names(discover(str(root), registered)) == ["a", "other"]
    # the Desktop is watched, here it is not the root itself
    assert names(discover(str(tmp_path), registered, watched=[str(root)])) == ["a", "other"]


def test_skipped_folders(root: Path) -> None:
    for name in ("node_modules", "Build", ".cache", "private"):
        touch(root / name / "x" / "package.json")
    touch(root / "privateer" / "go.mod")
    touch(root / "app" / "go.mod")
    repo(root / "app" / "node_modules" / "dep")
    found = discover(str(root), {}, exclude=[str(root / "PRIVATE")])
    assert names(found) == ["app", "privateer"] and found.proposals[0].repositories == []


def test_depth(root: Path) -> None:
    touch(root / "1" / "2" / "3" / "four" / "go.mod")
    touch(root / "1" / "2" / "3" / "x" / "five" / "go.mod")
    assert names(discover(str(root), {})) == ["four"]
    assert names(discover(str(root), {}, depth=3)) == []
    assert names(discover(str(root), {}, depth=5)) == ["four", "five"]


@pytest.mark.windows
def test_links_are_not_followed(tmp_path: Path, root: Path) -> None:
    repo(tmp_path / "elsewhere" / "app")
    cmd = ["cmd", "/c", "mklink", "/J", str(root / "link"), str(tmp_path / "elsewhere")]
    subprocess.run(cmd, check=True, capture_output=True)
    assert discover(str(root), {}) == Discovery()


def test_unreadable_folder_is_reported(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    touch(root / "app" / "go.mod")
    (root / "locked").mkdir()
    real = os.scandir

    def scandir(path: str) -> object:
        if path.endswith("locked"):
            raise PermissionError(path)
        return real(path)

    monkeypatch.setattr("magnet.projects.discovery.os.scandir", scandir)
    found = discover(str(root), {})
    assert names(found) == ["app"] and found.unreadable == [str(root / "locked")]


# ------------------------------------------------------------------ magnet project discover


def run(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    return main(["project", *argv], out, err), out.getvalue(), err.getvalue()


def test_command(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(project_cli, "_watched", lambda _settings: [str(root)])
    app, new = repo(root / "app"), repo(root / "new")
    assert "app" in run("discover", str(root))[1]  # works without a database
    assert run("add", "App", "--path", str(app))[0] == 0
    assert run("edit", "App", "--archive")[0] == 0
    code, out, _ = run("discover", str(root))
    proposed, _, registered = out.partition("Already registered: App")
    assert code == 0 and str(new) in proposed
    assert str(app) not in proposed and str(app) in registered
    assert "Nothing was registered" in out
    assert "new" not in run("list", "--all")[1]
    assert "No new projects" in run("discover", str(app))[1]


def test_command_refuses(root: Path) -> None:
    assert "no such folder" in run("discover", str(root / "none"))[2]
    assert "whole drive" in run("discover", root.anchor)[2]
    with pytest.raises(SystemExit):
        run("discover", str(root), "--depth", "0")
