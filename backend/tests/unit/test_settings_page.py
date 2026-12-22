"""M5.7: the settings page."""

from __future__ import annotations

import html
import re
import sqlite3
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from magnet.attribution import Outcome
from magnet.core.config import load_settings, settings_file
from magnet.database.engine import read_only_url
from magnet.database.models import ContextLogRow, ExcludedPatternRow, FileRow
from magnet.database.repositories.exclusions import load_exclusion_set
from magnet.engine.gate import exclusion_leaks
from magnet.projects import roots
from tests.demo import DAY, HOUR, Demo
from tests.web import NOW, Browser


def section(web: Browser, name: str) -> str:
    """What a person reads under one heading, on one line."""
    page = web.get("/settings")
    part = page[page.index(f'<h2 id="{name}"') :]
    part = part[: part.find("<h2 ", 10)]
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", part)).split())


def change(web: Browser, name: str, **data: object) -> str:
    """Send a form. Returns what the page then says."""
    answer = web.post(f"/settings/{name}", dict(data))
    assert answer.status_code == 303, answer.text
    assert answer.headers["location"].startswith("/settings#")
    found = re.search(r'<p class="notice (\w+)">(.*?)</p>', web.get("/settings"))
    assert found is not None
    return f"{found.group(1)}: {html.unescape(found.group(2))}"


def test_the_page_shows_what_is_set(web: Browser) -> None:
    page = web.get("/settings")
    assert page.count('name="known"') == page.count(" checked> ") - 1 == 4  # and one to delete
    assert 'name="days" min="1" max="3650" value="30"' in page
    for name, value in (("auto_min_score", 0.6), ("auto_min_margin", 0.2)):
        assert re.search(rf'name="{name}"[^>]* value="{value}"', page)
    assert "keepass.exe" in section(web, "exclusions")
    assert "Nothing yet." in section(web, "learned")
    assert str(settings_file()) in html.unescape(page)


# ------------------------------------------------------------------ folders


def test_watch_another_folder_and_stop_again(web: Browser, tmp_path: Path) -> None:
    work = tmp_path / "Work"
    work.mkdir()
    said = change(web, "folders", add=f'"{work}"')  # as copied from the Explorer
    assert said == f"done: {work} is watched. What lies there already is known, not new."
    assert web.controls.applied[-1].extra_watched_folders == [work]
    assert load_settings().extra_watched_folders == [work]
    assert str(work) in section(web, "folders")

    assert "watched already" in change(web, "folders", add=str(work))
    (work / "inside").mkdir()
    assert "watched already" in change(web, "folders", add=str(work / "inside"))

    change(web, "folders", remove=str(work).upper())
    assert load_settings().extra_watched_folders == []
    assert "problem: This folder is not watched" in change(web, "folders", remove=str(work))


def test_folders_that_cannot_be_watched(web: Browser, tmp_path: Path) -> None:
    for folder, why in {
        "": "Which folder?",
        str(tmp_path / "typo"): "No such folder",
        str(tmp_path): "Magnet keeps its own data there",
        str(web.services.settings.data_dir): "Magnet keeps its own data there",
        tmp_path.anchor: "a whole drive",
    }.items():
        assert why in change(web, "folders", add=folder)
    assert web.controls.applied == []


def test_the_usual_folders_can_be_left_out(web: Browser) -> None:
    change(web, "folders", known=["downloads", "desktop"])
    assert load_settings().watched_known_folders == ["desktop", "downloads"]
    assert web.get("/settings").count(" checked> ") == 3
    assert "keep at least one" in change(web, "folders", known=[])
    assert load_settings().watched_known_folders == ["desktop", "downloads"]


def test_where_projects_are_looked_for(web: Browser, s: Session, tmp_path: Path) -> None:
    assert "1 to 6" in change(web, "roots", add=str(tmp_path), depth="9")
    change(web, "roots", add=str(tmp_path), depth="2")
    assert f"{tmp_path} 2 levels deep" in section(web, "roots")
    web.controls.write(lambda session: roots.set_ignored(session, r"C:\old", True))
    assert r"C:\old never proposed" in section(web, "roots")
    change(web, "roots", propose=r"C:\old")
    change(web, "roots", remove=str(tmp_path))
    assert (roots.roots(s), roots.ignored(s)) == ([], [])


# ------------------------------------------------------------------ what is not recorded


def test_exclusions_are_understood_as_meant(web: Browser, s: Session, tmp_path: Path) -> None:
    said = [
        change(web, "exclusions", kind=kind, pattern=pattern)
        for kind, pattern in (
            ("process", "outlook"),
            ("process", r"C:\Apps\Signal.exe"),
            ("title_regex", "salary|payslip"),
            ("path", str(tmp_path)),
            ("extension", "*.TAX"),
        )
    ]
    what = ["outlook.exe", "Signal.exe", "salary|payslip", str(tmp_path), ".tax"]
    assert said == [f"done: {w} is not recorded from now on." for w in what]
    assert web.controls.exclusions_read == 5
    found = load_exclusion_set(s)
    assert found.window_excluded("OUTLOOK.EXE", None, None)
    assert found.window_excluded("signal.exe", None, None)
    assert found.window_excluded("chrome.exe", None, "My Payslip 2026")
    assert found.path_excluded(str(tmp_path / "a" / "b.txt"))
    assert found.path_excluded(r"C:\x\2026.tax")


@pytest.mark.parametrize(
    ("kind", "pattern", "why"),
    [
        ("process", " ", "What should be left out?"),
        ("title_regex", "salary (", "not a valid pattern"),
        ("title_regex", "a*", "fits every window"),
        ("extension", "tar.gz", "A file type looks like .pdf"),
        ("extension", ".", "A file type looks like .pdf"),
        ("path", r"C:\no such folder", "No such folder"),
        ("path", "Private", "No such folder"),
        ("smell", "x", "What kind"),
    ],
)
def test_exclusions_that_would_do_nothing_or_too_much(
    web: Browser, s: Session, kind: str, pattern: str, why: str
) -> None:
    before = s.scalar(select(func.count(ExcludedPatternRow.id)))
    assert why in change(web, "exclusions", kind=kind, pattern=pattern)
    s.rollback()
    assert s.scalar(select(func.count(ExcludedPatternRow.id))) == before


def test_standard_exclusions_are_turned_off_not_removed(web: Browser, s: Session) -> None:
    rule = s.scalars(
        select(ExcludedPatternRow).where(ExcludedPatternRow.pattern == "bitwarden.exe")
    )
    number = rule.one().id
    s.rollback()
    assert "not removed" in change(web, "exclusions", remove=number)
    assert "recorded again" in change(web, "exclusions", off=number)
    assert "bitwarden.exe (off: it is recorded) Turn on" in section(web, "exclusions")
    assert not load_exclusion_set(s).process_excluded("bitwarden.exe")
    s.rollback()
    change(web, "exclusions", kind="process", pattern="Bitwarden")  # typed again: on, not twice
    assert load_exclusion_set(s).process_excluded("bitwarden.exe")
    assert section(web, "exclusions").casefold().count("bitwarden") == 1


def test_your_own_exclusion_can_be_removed(web: Browser, s: Session) -> None:
    change(web, "exclusions", kind="title_regex", pattern="salary")
    number = s.scalars(select(ExcludedPatternRow.id).where(ExcludedPatternRow.pattern == "salary"))
    assert "salary is recorded again" in change(web, "exclusions", remove=number.one())
    assert "does not exist any more" in change(web, "exclusions", remove=99_999)
    assert "whole number" in change(web, "exclusions", remove="x")


def test_private_apps_are_proposed_if_they_were_seen(web: Browser, s: Session, d: Demo) -> None:
    assert "Mail and chat" not in section(web, "exclusions")
    d.window(NOW - HOUR, "OUTLOOK.EXE", "Inbox")
    d.window(NOW - HOUR + 1, "Code.exe", "app.py")
    s.commit()
    assert "Mail and chat apps seen on this PC: Exclude Outlook" in section(web, "exclusions")
    assert '<option value="code.exe">' in web.get("/settings")
    change(web, "exclusions", kind="process", pattern="outlook.exe")
    assert "Mail and chat" not in section(web, "exclusions")


def test_the_report_does_not_call_older_records_leaks(web: Browser, s: Session, d: Demo) -> None:
    def leaks() -> int:
        db = web.services.settings.db_path
        con = sqlite3.connect(db)
        try:
            return exclusion_leaks(con, read_only_url(db))
        finally:
            con.close()

    d.window(NOW - HOUR, "keepass.exe", "x")
    s.commit()
    assert leaks() == 1  # a standard rule that did not work
    change(web, "exclusions", kind="process", pattern="outlook")
    d.window(NOW - HOUR, "outlook.exe", "from before the rule")
    s.commit()
    assert leaks() == 0
    d.window(NOW + 1, "outlook.exe", "after it")
    s.commit()
    assert leaks() == 1


# ------------------------------------------------------------------ titles, learning, decisions


def test_how_long_titles_are_kept(web: Browser) -> None:
    assert change(web, "titles", days="1") == "done: Window titles are deleted after 1 day."
    assert load_settings().title_retention_days == 1
    for wrong in ("0", "4000", "ten", "-3", ""):
        assert change(web, "titles", days=wrong).startswith("problem: ")
    assert [a.title_retention_days for a in web.controls.applied] == [1]


def test_what_was_learned_can_be_deleted(web: Browser, s: Session, d: Demo) -> None:
    atlas = d.project("Atlas", r"C:\work\atlas")
    for n in range(2):
        file = d.file(f"harbor plan {n}.pdf", HOUR, host="files.example.org")
        d.decided(file, Outcome.UNATTRIBUTED)
    s.commit()
    project = d.public_project(atlas)
    for row in s.scalars(select(FileRow)).all():
        web.press("/inbox/answer", {"file": row.public_id, "answer": project})
    web.services.clock.advance(1_000)  # type: ignore[attr-defined]
    found = section(web, "learned")
    assert "comes from files.example.org Atlas 2 for 0.55 Delete" in found
    assert "has in its name harbor Atlas 2 for 0.55 Delete" in found

    assert "is forgotten" in change(web, "learned", forget="domain:files.example.org")
    web.services.clock.advance(1_000)  # type: ignore[attr-defined]
    found = section(web, "learned")
    assert "files.example.org" not in found and "harbor" in found
    assert "What should be forgotten?" in change(web, "learned", forget="smell:x")


def test_the_limits_of_a_decision(web: Browser) -> None:
    good = {"auto_min_score": "0,8", "auto_min_margin": "0.3", "unsure_min_score": "0.4"}
    assert change(web, "thresholds", **good).startswith("done: ")
    used = web.controls.applied[-1]
    assert (used.auto_min_score, used.auto_min_margin, used.unsure_min_score) == (0.8, 0.3, 0.4)
    for wrong in ({"auto_min_score": "2"}, {"auto_min_margin": ""}, {"unsure_min_score": "0.9"}):
        assert change(web, "thresholds", **{**good, **wrong}).startswith("problem: ")
    change(web, "thresholds", standard="1", **good)
    assert load_settings().auto_min_score == 0.6
    assert settings_file().read_text("utf-8") == ""  # the standard values are not written down


# ------------------------------------------------------------------ deleting


def test_nothing_is_deleted_without_the_box(web: Browser, s: Session, d: Demo) -> None:
    d.file("a.pdf", DAY, window=("Code.exe", "x"))
    s.commit()

    def left() -> tuple[int | None, int | None]:
        s.rollback()
        return (s.scalar(select(func.count(FileRow.id))),
                s.scalar(select(func.count(ContextLogRow.id))))  # fmt: skip

    assert "tick the box" in change(web, "delete", what="everything")
    assert "tick the box" in change(web, "delete", what="something", sure="1")
    assert left() == (1, 1)
    assert "Files keep their projects" in change(web, "delete", what="activity", sure="1")
    assert left() == (1, 0)
    assert "starts again from now" in change(web, "delete", what="everything", sure="1")
    assert left() == (0, 0)
