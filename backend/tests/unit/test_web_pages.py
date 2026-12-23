"""M5.3 to M5.5: the overview, the search and the project pages."""

from __future__ import annotations

import html
import re
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from magnet.api.routes.projects import LINKS
from magnet.attribution import Outcome
from magnet.database.models import FileEventRow, FileEventSource, FileEventType, FileRow, ProjectRow
from magnet.engine import health
from magnet.engine.inputs import load_projects
from magnet.engine.overview import overview
from magnet.projects import folders, merge, registry
from magnet.search.meaning import chips
from magnet.search.parser import parse
from magnet.search.query import find
from tests.demo import DAY, HOUR, Demo, fill
from tests.web import NOW, Browser


def text(page: str) -> str:
    """What a person reads, on one line."""
    main = page[page.index("<main") :]
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", main)).split())


def running(web: Browser, **components: dict[str, object]) -> None:
    health.write_status(
        web.services.settings.data_dir,
        {"pid": 1, "written_at_ms": NOW, "started_at_ms": NOW - HOUR, "components": components},
    )


# ------------------------------------------------------------------ M5.3 overview


def test_the_numbers_of_the_overview(s: Session, d: Demo) -> None:
    fill(s, NOW)
    found = overview(s, NOW)
    assert (found.automatic, found.waiting) == (18, 10)
    assert found.files == 18 + 10 + 1  # and the one from before Magnet, not the lost one
    assert [p.view.name for p in found.projects] == ["Atlas", "Harbor", "Smart Task Manager"]
    said = [(e.said, e.name) for e in found.events]
    assert ("Deleted", "draft.docx") in said
    assert all(name != "before magnet.txt" for _, name in said)


def test_many_saves_are_one_line(s: Session, d: Demo) -> None:
    d.file("a.txt", HOUR)
    row = s.get_one(FileRow, 1)
    for n in range(5):
        s.add(
            FileEventRow(
                file_id=row.id,
                event_type=FileEventType.MODIFIED,
                new_path=row.current_path,
                ts=NOW - 5 + n,
                source=FileEventSource.WATCHER,
            )
        )
    s.flush()
    events = overview(s, NOW).events
    assert [(e.said, e.times, e.ts) for e in events] == [
        ("Changed", 5, NOW - 1),
        ("New", 1, NOW - HOUR),
    ]


def test_the_overview_says_if_magnet_records(web: Browser) -> None:
    assert "Not recording" in web.get("/")
    running(web, writer={"alive": True})
    assert "<h1>Recording</h1>" in web.get("/")
    running(web, writer={"alive": True}, file_watcher={"alive": False})
    page = web.get("/")
    assert "<h1>Something has stopped</h1>" in page
    assert "file watcher : STOPPED" in text(page)
    assert "Restart Magnet to start it again." in page


def test_pause_and_resume_from_the_page(web: Browser) -> None:
    running(web)
    pause = web.services.pause
    assert web.post("/pause", {"minutes": "60"}).status_code == 303
    assert pause.status().until == NOW + HOUR
    page = web.get("/")
    assert "<h1>Paused</h1>" in page and "Nothing is recorded until today" in page
    assert '<span class="state warn">Paused</span>' in web.get("/inbox")
    web.post("/resume")
    assert not pause.is_paused()
    web.post("/pause")
    assert pause.status().until is None and pause.is_paused()
    web.post("/resume")
    for wrong in ("-1", "0", "x", "999999"):
        assert web.press("/pause", {"minutes": wrong}, status=409)
    assert not pause.is_paused()


# ------------------------------------------------------------------ M5.4 search


def the_chips(page: str) -> list[tuple[str, str]]:
    found = re.findall(
        r'<li class="chip".*?<span class="muted">([^<]*):</span> ([^<]*)</span> <a href="([^"]*)"',
        page,
        re.S,
    )
    return [(f"{k}: {html.unescape(v)}", html.unescape(link)) for k, v, link in found]


def test_a_search_shows_how_it_was_read(web: Browser, s: Session, d: Demo) -> None:
    fill(s, NOW)
    s.commit()
    page = web.get("/search", q="pdfs from last week project:ATL contract")
    said = the_chips(page)
    assert [t for t, _ in said] == [
        "type: pdf",
        "arrived: Mon 14 Dec 2026 to Sun 20 Dec 2026",
        "project: Atlas",
        "text: contract",
    ]
    assert said[0][1] == "/search?q=from+last+week+project%3AATL+contract"
    assert said[3][1] == "/search?q=pdfs+from+last+week+project%3AATL"
    assert "No file fits." in page


def test_every_part_can_be_taken_away(s: Session) -> None:
    from magnet.core.clock import ms_to_datetime

    today = ms_to_datetime(NOW).date()
    for typed in (
        "pdfs last week",
        '"last week" pdfs',
        "report report.pdf from github.com in vs code",
        'project:"A B" invoice "two words"',
        "pdf PDFs a",
    ):
        left = typed
        for _ in range(12):
            parts = list(chips(find(s, parse(left, today))))
            if not parts:
                break
            assert parts[0].without != left, typed
            left = parts[0].without
        assert not list(chips(find(s, parse(left, today)))), typed


def test_a_result_has_what_the_spec_asks_for(
    web: Browser,
    s: Session,
    d: Demo,
) -> None:
    fill(s, NOW)
    s.commit()
    seen = text(web.get("/search", q="brief"))
    for part in (
        "1 file, newest first.",
        "brief.pdf",
        "pdf · today",
        "in Chrome: “brief.pdf - inbox”",
        "from mail.example.com",
        "Atlas 0.84 Assigned to Atlas (0.84).",
        r"C:\Users\sam\Downloads\brief.pdf",
        "Open Show in its folder",
    ):
        assert part in seen, part
    lost = text(web.get("/search", q="draft", status="missing"))
    assert "not there any more" in lost and "Open its last folder" in lost
    assert r"C:\Users\sam\Downloads\Old\draft.docx" in lost


def test_the_lists_add_words_to_the_search(web: Browser, s: Session, d: Demo) -> None:
    fill(s, NOW)
    s.commit()

    def go(**asked: str) -> str:
        answer = web.client.get("/search", params=asked)
        assert answer.status_code == 303
        return str(answer.headers["location"])

    assert go(q="x", project="Atlas") == "/search?q=x+project%3A%22Atlas%22"
    assert go(q="", type="pdfs", status="missing") == "/search?q=pdfs&status=missing"
    assert go(q="a", date="last week", app="vs code") == "/search?q=a+last+week+in+vs+code"
    page = web.get("/search", q='project:"Atlas"', outcome="auto", status="present")
    assert [t for t, _ in the_chips(page)] == [
        "project: Atlas",
        "state: present",
        "decision: placed automatically",
    ]
    assert "6 files" in page
    assert web.get("/search", q="", outcome="nonsense", limit="x")


def test_only_so_many_results_at_once(web: Browser, s: Session, d: Demo) -> None:
    for n in range(60):
        d.file(f"f{n}.pdf", n)
    s.commit()
    page = web.get("/search")
    assert "The newest of 60 files." in page
    assert page.count('class="found"') == 50
    more = re.search(r'href="([^"]*limit=200)"', page)
    assert more is not None
    assert web.get(html.unescape(more[1])).count('class="found"') == 60


# ------------------------------------------------------------------ M5.5 projects


def test_the_list_of_projects(web: Browser, s: Session, d: Demo) -> None:
    fill(s, NOW)
    old = d.project("Old one")
    s.get_one(ProjectRow, old).archived = True
    s.commit()
    seen = text(web.get("/projects"))
    assert r"Atlas C:\work\atlas atlas-web, ATL today" in seen
    assert "Old one (archived) never" in seen


def test_a_project_and_what_happened_in_it(web: Browser, s: Session, d: Demo) -> None:
    fill(s, NOW)
    s.commit()
    here = f"/projects/{d.public_project(1)}"
    page = web.get(here)
    seen = text(page)
    assert "Downloaded brief.pdf from mail.example.com (auto, 0.84)" in seen
    assert "Today, 22 December" in seen
    assert seen.index("Today, 22 December") < seen.index("21 December")
    assert f'<a href="/files/{d.public(16)}">' in page or "/files/" in page
    assert r"C:\work\atlas" in seen and "ATL short form" in seen
    assert web.get(here, days="365") and web.get(here, days="3; drop")
    assert "/search?q=project%3A%22Atlas%22" in page
    web.get("/projects/nobody", code=404)
    web.get("/projects/1", code=404)


def test_many_files_at_once_are_one_line(web: Browser, s: Session, d: Demo) -> None:
    folder = r"C:\Users\sam\work\atlas"
    project = d.project("Atlas", folder)
    for n in range(LINKS + 3):
        d.file(f"page {n}.html", HOUR - n * 100, folder=folder)
    s.commit()
    page = web.get(f"/projects/{d.public_project(project)}")
    happened = page[page.index("<details") : page.index("and 3 more")]
    assert happened.count('<li><a href="/files/') == LINKS


def test_adding_and_editing_a_project(
    web: Browser,
    s: Session,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(folders, "watched", lambda _: [str(tmp_path / "home" / "Desktop")])
    work, second = tmp_path / "home" / "work", tmp_path / "second"
    for folder in (work / ".git", second, tmp_path / "home" / "Desktop"):
        folder.mkdir(parents=True)
    (work / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="ascii")

    def views() -> list[registry.ProjectView]:
        s.commit()
        return registry.list_projects(s, archived=True)

    answer = web.post("/projects", {"name": "Atlas", "folder": f'"{work}"'})
    here = answer.headers["location"]
    assert here == f"/projects/{s.query(ProjectRow).one().public_id}"
    assert "Atlas is added." in web.get(here)
    assert "Git repositories" in web.get(here)

    web.press(here, {"add_folder": str(second)})
    web.press(here, {"main_folder": str(second)})
    web.press(here, {"add_alias": "atlas.example.com"})
    web.press(here, {"add_alias": "github.com/me/atlas"})
    [view] = views()
    assert view.paths == [str(second), str(work)]
    assert ("domain", "atlas.example.com") in view.aliases
    web.press(here, {"remove_folder": str(work)})
    for kind, value in view.aliases:
        web.press(here, {"remove_alias": f"{kind}:{value}"})
    [view] = views()
    assert (view.paths, view.aliases) == ([str(second)], [])

    about = {"name": "Atlas 2", "stage": "Active", "type": "", "description": "Maps"}
    web.press(here, about)
    [view] = views()
    assert (view.name, view.stage, view.type, view.description) == (
        "Atlas 2",
        "Active",
        None,
        "Maps",
    )
    web.press(here, {**about, "archived": "1"})
    assert views()[0].archived
    web.press(here, about)
    assert not views()[0].archived


def test_changes_that_are_refused(
    web: Browser,
    s: Session,
    d: Demo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(folders, "watched", lambda _: [str(tmp_path / "Desktop")])
    d.project("Atlas")
    d.project("Beacon")
    s.commit()
    here = f"/projects/{d.public_project(1)}"
    for data, why in (
        ({"add_folder": str(tmp_path / "none")}, "No such folder"),
        ({"add_folder": ""}, "Which folder?"),
        ({"add_folder": "C:\\"}, "whole drive"),
        ({"add_folder": str(tmp_path)}, "contains the watched folder"),
        ({"add_alias": ""}, "cannot be empty"),
        ({"name": "beacon"}, "already a project"),
        ({}, "Nothing to change"),
    ):
        assert why in web.press(here, data, status=409)["text"], data
    web.post("/projects", {"name": "atlas"})
    assert "There is already a project named" in web.get("/projects")
    assert len(registry.list_projects(s)) == 2


def test_the_page_of_a_merged_project_leads_to_the_other(
    web: Browser,
    s: Session,
    d: Demo,
) -> None:
    a, b = d.project("Atlas"), d.project("Beacon")
    merge.merge(s, a, b, NOW)
    s.commit()
    answer = web.client.get(f"/projects/{d.public_project(a)}")
    assert answer.headers["location"] == f"/projects/{d.public_project(b)}"


def test_no_page_needs_inline_code(web: Browser, s: Session, d: Demo) -> None:
    fill(s, NOW - DAY)
    s.commit()
    for path in ("/", "/search?q=pdfs", "/projects", f"/projects/{d.public_project(1)}"):
        page = web.get(path)
        assert not re.search(r"\sstyle=|\son\w+=|<style|<script(?! src=\"/static/)", page), path
        assert not re.search(r"(?:src|href|action)=\"(?:https?:)?//", page), path


def test_an_unsure_file_is_not_said_to_have_a_project(
    web: Browser,
    s: Session,
    d: Demo,
) -> None:
    a = d.project("Atlas")
    d.decided(d.file("a.pdf"), Outcome.UNSURE, (a, 0.4))
    s.commit()
    assert "In the inbox Not sure, best guess Atlas (0.40)." in text(web.get("/search", q="a.pdf"))


def test_a_place_is_added_and_can_become_a_project(web: Browser, s: Session, d: Demo) -> None:
    assert "Somewhere your files go that is no project" in web.get("/projects")
    here = web.post("/projects", {"name": "Studies", "folder": "", "type": "place"})
    page = web.get(here.headers["location"])
    assert "A place, not a project." in page
    [place] = load_projects(s)
    assert place.place
    assert "Somewhere your files go" not in web.get("/projects")
    assert overview(s, NOW).projects == ()  # the overview shows the work on projects
    # Saving it unchanged keeps it a place; without the tick it is a project.
    web.post(here.headers["location"], {"name": "Studies", "place": "1"})
    s.commit()
    assert load_projects(s)[0].place
    web.post(here.headers["location"], {"name": "Studies", "type": "course"})
    s.commit()
    assert not load_projects(s)[0].place
