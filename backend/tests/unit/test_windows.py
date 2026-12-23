"""M3.6: which project a window belongs to."""

from __future__ import annotations

import pytest

from magnet.attribution import Alias, Project
from magnet.attribution.windows import (
    BROWSER_NAME,
    BROWSER_REPOSITORY,
    DOCUMENT_NAME,
    EXPLORER_FOLDER,
    IDE_FOLDER,
    IDE_NAME,
    PATH_IN_TITLE,
    WindowMatch,
    WindowResolver,
    WindowRule,
    single_project,
)
from magnet.core.observations import AliasKind, ContextEvent, WindowObservation

ATLAS = Project(
    1,
    "Atlas",
    (r"C:\Users\sam\Desktop\atlas-web", r"C:\Users\sam\Work\Atlas Docs"),
    (
        Alias(AliasKind.NAME, "Atlas Bikes"),
        Alias(AliasKind.REMOTE_URL, "https://github.com/sam-dev/atlas-web"),
        Alias(AliasKind.DOMAIN, "atlasbikes.example"),
    ),
)
ECOLE = Project(2, "École", (r"C:\Users\sam\Desktop\École Projet",), ())
NESTED = Project(3, "Atlas API", (r"C:\Users\sam\Desktop\atlas-web\api",), ())
TINY = Project(4, "UI", (r"C:\Users\sam\Desktop\ui",), ())
RESOLVER = WindowResolver((ATLAS, ECOLE, NESTED, TINY))


def win(process: str, title: str | None, *, excluded: bool = False) -> WindowObservation:
    return WindowObservation(
        ts=1,
        event=ContextEvent.FOREGROUND,
        process_name=process,
        window_title=title,
        excluded=excluded,
    )


def got(process: str, title: str) -> list[tuple[int, float, WindowRule]]:
    return [(m.project_id, m.strength, m.rule) for m in RESOLVER.resolve(win(process, title))]


@pytest.mark.parametrize(
    "title",
    [
        "atlas-web - Visual Studio Code",
        "index.ts - atlas-web - Visual Studio Code",
        "● index.ts - atlas-web - Visual Studio Code",
        "index.ts - atlas-web [WSL: Ubuntu] - Visual Studio Code",
        "index.ts - atlas-web (Workspace) - Visual Studio Code",
        "index.ts - ATLAS-WEB - Visual Studio Code - Insiders",
    ],
)
def test_vscode_folder_in_title(title: str) -> None:
    assert got("Code.exe", title) == [(1, IDE_FOLDER, WindowRule.IDE_WORKSPACE)]


def test_vscode_name_alias_accents_and_cursor() -> None:
    assert got("Code.exe", "notes.md - Atlas Bikes - Visual Studio Code") == [
        (1, IDE_NAME, WindowRule.IDE_WORKSPACE)
    ]
    assert got("Cursor.exe", "a.py - école projet - Cursor") == [
        (2, IDE_FOLDER, WindowRule.IDE_WORKSPACE)
    ]


@pytest.mark.parametrize(
    "title",
    [
        "Visual Studio Code",  # nothing open
        "README.md - Visual Studio Code",  # a single file
        "atlas-web.md - other - Visual Studio Code",  # file named like the project
        "Release Notes: 1.149.0 - Visual Studio Code",
        "index.ts - atlas-web",  # not VS Code's default title
    ],
)
def test_vscode_without_project(title: str) -> None:
    assert got("Code.exe", title) == []


def test_jetbrains_project_and_path() -> None:
    assert got("pycharm64.exe", "atlas-web \u2013 main.py") == [
        (1, IDE_FOLDER, WindowRule.IDE_WORKSPACE)
    ]
    title = r"api [C:\Users\sam\Desktop\atlas-web\api]" + " \u2013 App.java"
    # "api" is the nested project's folder name, and its path agrees.
    assert got("idea64.exe", title) == [(3, IDE_FOLDER, WindowRule.IDE_WORKSPACE)]


def test_path_in_any_title_most_specific_folder_wins() -> None:
    assert got("WindowsTerminal.exe", r"C:\Users\sam\Desktop\atlas-web\src") == [
        (1, PATH_IN_TITLE, WindowRule.PATH)
    ]
    assert got("WindowsTerminal.exe", r"Administrator: C:\Users\sam\Desktop\atlas-web\api\v2") == [
        (3, PATH_IN_TITLE, WindowRule.PATH)
    ]
    # A path with spaces, followed by more title.
    assert got("cmd.exe", r"C:\Users\sam\Work\Atlas Docs\specs - npm run build") == [
        (1, PATH_IN_TITLE, WindowRule.PATH)
    ]
    assert got("explorer.exe", r"C:\Users\sam\Desktop\École Projet") == [
        (2, PATH_IN_TITLE, WindowRule.PATH)
    ]


@pytest.mark.parametrize(
    "title",
    [
        r"C:\Windows\System32\cmd.exe",
        r"C:\Users\sam\Desktop\atlas-website",  # only looks like the folder
        "Windows Terminal",
    ],
)
def test_terminal_without_project(title: str) -> None:
    assert got("WindowsTerminal.exe", title) == []


def test_explorer_folder_name() -> None:
    assert got("explorer.exe", "atlas-web") == [(1, EXPLORER_FOLDER, WindowRule.EXPLORER_FOLDER)]
    assert got("explorer.exe", "École Projet - File Explorer") == [
        (2, EXPLORER_FOLDER, WindowRule.EXPLORER_FOLDER)
    ]
    assert got("explorer.exe", "Downloads - File Explorer") == []
    assert got("explorer.exe", "Atlas") == []  # a project name is not a folder


def test_browser_repository_and_words() -> None:
    assert got("firefox.exe", "sam-dev/atlas-web: bikes shop \u2014 Mozilla Firefox") == [
        (1, BROWSER_REPOSITORY, WindowRule.BROWSER_REPOSITORY)
    ]
    assert got("firefox.exe", "Atlas pricing \u2014 Mozilla Firefox") == [
        (1, BROWSER_NAME, WindowRule.BROWSER_NAME)
    ]
    assert got("firefox.exe", "Atlassian Jira \u2014 Mozilla Firefox") == []
    assert got("firefox.exe", "other-dev/atlas-web-fork \u2014 Mozilla Firefox") == []


def test_other_apps_weak_document_name_and_short_names_ignored() -> None:
    assert got("WINWORD.EXE", "Atlas offer.docx - Word") == [
        (1, DOCUMENT_NAME, WindowRule.DOCUMENT_NAME)
    ]
    assert got("Spotify.exe", "UI - Some Band") == []  # "UI" is too short to mean anything
    assert got("claude.exe", "Claude") == []


def test_two_projects_are_both_returned_and_single_project_refuses_a_tie() -> None:
    matches = RESOLVER.resolve(win("firefox.exe", "Atlas vs École \u2014 Mozilla Firefox"))
    assert {m.project_id for m in matches} == {1, 2}
    assert single_project(matches) is None
    stronger = (
        WindowMatch(1, 0.8, WindowRule.PATH, "x"),
        WindowMatch(2, 0.4, WindowRule.BROWSER_NAME, "y"),
    )
    assert single_project(stronger) == stronger[0]
    assert single_project(()) is None


def test_excluded_or_untitled_window_says_nothing() -> None:
    assert RESOLVER.resolve(win("Code.exe", "atlas-web - Visual Studio Code", excluded=True)) == ()
    assert RESOLVER.resolve(win("Code.exe", None)) == ()


def test_strongest_match_per_project() -> None:
    # IDE project (0.85) and its path (0.80) for the same project: one match.
    title = r"atlas-web [C:\Users\sam\Desktop\atlas-web]" + " \u2013 main.py"
    m = RESOLVER.resolve(win("pycharm64.exe", title))
    assert len(m) == 1 and m[0].strength == IDE_FOLDER and m[0].matched == "atlas-web"


def test_the_name_of_a_place_in_a_title_says_nothing() -> None:
    """ "Personal" is in the title of every Edge window; what the user typed still counts."""
    place = Project(
        9, "Personal", (r"C:\Users\sam\Holiday",), (Alias(AliasKind.NAME, "Lisbon"),), place=True
    )
    resolver = WindowResolver((place,))
    for title in ("News - Personal - Edge", "Holiday plans - Notes"):
        assert resolver.resolve(win("app.exe", title)) == ()
    assert resolver.resolve(win("code.exe", "a.py - Personal - Visual Studio Code")) == ()
    for title in ("Lisbon map", r"C:\Users\sam\Holiday\map.png"):
        assert [m.project_id for m in resolver.resolve(win("app.exe", title))] == [9]


def test_an_everyday_folder_name_is_not_looked_for_as_a_word() -> None:
    path = r"C:\Users\sam\Desktop\Project"
    resolver = WindowResolver((Project(1, "Harbor site", (path,)),))
    for process in ("firefox.exe", "notes.exe"):
        assert resolver.resolve(win(process, "How to start a project")) == ()
    for process, title in (
        ("code.exe", "page.tsx - project - Visual Studio Code"),
        ("explorer.exe", "Project - File Explorer"),
        ("notes.exe", path + r"\plan.md"),
        ("notes.exe", "Harbor site"),
    ):
        assert [m.project_id for m in resolver.resolve(win(process, title))] == [1], title
    # Typed by the user as another name, the same word counts.
    typed = Project(1, "Harbor site", (path,), (Alias(AliasKind.NAME, "project"),))
    assert WindowResolver((typed,)).resolve(win("notes.exe", "My project"))
