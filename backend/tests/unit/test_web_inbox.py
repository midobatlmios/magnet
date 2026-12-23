"""M5.2: the inbox and the page of one file. Every action records a review."""

from __future__ import annotations

import re

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from magnet.attribution import Outcome
from magnet.core.errors import MagnetError
from magnet.database.models import AttributionRow, FileRow, ReviewRow, ReviewVerdict, ReviewVia
from magnet.engine import inbox
from magnet.projects import merge
from tests.demo import DAY, HOUR, MINUTE, Demo
from tests.web import NOW, Browser


def reviews(s: Session) -> list[tuple[str, str, int | None, str]]:
    """(file, verdict, project, via) in the order they were made."""
    s.commit()  # and see what the page wrote
    rows = s.scalars(select(ReviewRow).order_by(ReviewRow.id))
    out = []
    for r in rows:
        row = s.get_one(AttributionRow, r.attribution_id)
        name = s.get_one(FileRow, row.file_id).original_name
        out.append((name, r.verdict.value, r.correct_project_id, r.via.value))
    return out


def shown(page: str) -> list[str]:
    return re.findall(r'class="name"[^>]*>([^<]*)</a>', page)


# ------------------------------------------------------------------ which files wait


def test_unsure_files_first_then_the_newest(s: Session, d: Demo) -> None:
    atlas = d.project("Atlas")
    for name, ago, outcome in (
        ("old guess", 3, Outcome.UNSURE),
        ("new other", 0, Outcome.UNATTRIBUTED),
        ("old other", 2, Outcome.UNATTRIBUTED),
        ("new guess", 1, Outcome.UNSURE),
        ("clear", 0, Outcome.AUTO),
        ("private", 0, Outcome.EXCLUDED),
    ):
        scores = ((atlas, 0.4),) if outcome in (Outcome.UNSURE, Outcome.AUTO) else ()
        d.decided(d.file(name, ago * HOUR), outcome, *scores)
    d.file("never decided")
    found = inbox.inbox(s)
    assert [i.file.name for i in found.items] == [
        "new guess",
        "old guess",
        "new other",
        "old other",
    ]
    assert (found.unsure, found.unattributed, found.total) == (2, 2, 4)
    assert inbox.waiting(s) == 4


def test_only_so_many_at_once_but_all_are_counted(s: Session, d: Demo) -> None:
    for n in range(5):
        d.decided(d.file(f"f{n}", n * HOUR), Outcome.UNATTRIBUTED)
    found = inbox.inbox(s, limit=3)
    assert (len(found.items), found.total) == (3, 5)


def test_files_that_are_gone_wait_apart(s: Session, d: Demo) -> None:
    from magnet.database.models import FileEventSource
    from magnet.database.repositories import files

    d.decided(d.file("here"), Outcome.UNATTRIBUTED)
    d.decided(d.file("gone", folder=r"C:\tmp"), Outcome.UNATTRIBUTED)
    files.record_deleted(s, r"C:\tmp\gone", NOW, FileEventSource.WATCHER)
    found = inbox.inbox(s)
    assert ([i.file.name for i in found.items], found.gone) == (["here"], 1)
    assert inbox.waiting(s) == 1
    assert [i.file.name for i in inbox.inbox(s, gone=True).items] == ["gone"]


def test_the_candidates_come_first_then_the_other_projects(s: Session, d: Demo) -> None:
    ids = {name: d.project(name) for name in ("Atlas", "Beacon", "Canal", "Delta", "Old")}
    s.get_one(merge.ProjectRow, ids["Old"]).archived = True
    d.decided(d.file("a"), Outcome.UNSURE, (ids["Delta"], 0.5), (ids["Beacon"], 0.3))
    [item] = inbox.inbox(s).items
    assert [(c.name, c.score) for c in item.choices] == [
        ("Delta", 0.5),
        ("Beacon", 0.3),
        ("Atlas", None),
        ("Canal", None),
    ]


def test_a_merged_candidate_is_the_project_it_is_part_of(s: Session, d: Demo) -> None:
    a, b, c = (d.project(n) for n in ("Atlas", "Beacon", "Canal"))
    d.decided(d.file("a"), Outcome.UNSURE, (a, 0.5), (b, 0.4), (c, 0.3))
    merge.merge(s, a, b, NOW)
    [item] = inbox.inbox(s).items
    assert [(x.name, x.score) for x in item.choices] == [("Beacon", 0.5), ("Canal", 0.3)]


# ------------------------------------------------------------------ groups


def test_files_alike_that_came_together_are_one_question(s: Session, d: Demo) -> None:
    a, b = d.project("Atlas"), d.project("Beacon")
    for name, ago, *scores in (
        ("Screenshot 1.png", 80, (a, 0.4)),  # more than half an hour before the next one
        ("Screenshot 2.png", 45, (b, 0.4), (a, 0.2)),
        ("Screenshot 3.png", 20),  # each one shortly after the one before
        ("logo.png", 21),  # not a screenshot
        ("plan.pdf", 20),
        ("Screenshot 4.png", 0, (b, 0.4)),
    ):
        outcome = Outcome.UNSURE if scores else Outcome.UNATTRIBUTED
        d.decided(d.file(name, ago * MINUTE), outcome, *scores)
    found = inbox.inbox(s)
    assert [[i.file.name for i in g.items] for g in found.groups] == [
        ["Screenshot 4.png", "Screenshot 3.png", "Screenshot 2.png"],
        ["Screenshot 1.png"],
        ["plan.pdf"],
        ["logo.png"],
    ]
    first = found.groups[0]
    assert first.unsure == 2
    # The mean over the files: 0.8 / 3 and 0.2 / 3.
    assert [(c.name, round(c.score or 0, 3)) for c in first.choices] == [
        ("Beacon", 0.267),
        ("Atlas", 0.067),
    ]


def test_a_group_has_a_limit(s: Session, d: Demo) -> None:
    for n in range(inbox.GROUP_MAX + 1):
        d.decided(d.file(f"img_{n}.jpg"), Outcome.UNATTRIBUTED)
    assert [len(g.items) for g in inbox.inbox(s).groups] == [inbox.GROUP_MAX, 1]


def test_what_is_answered_most_has_the_first_keys(s: Session, d: Demo) -> None:
    d.project("Atlas"), d.project("Canal")
    places = [d.place(n) for n in ("Belongings", "Studies")]
    assert [c.name for c in inbox.projects(s)] == ["Atlas", "Canal", "Belongings", "Studies"]
    d.decided(d.file("a.pdf"), Outcome.UNATTRIBUTED)
    inbox.answer(s, [d.public(1)], d.public_project(places[1]), ReviewVia.INBOX, NOW)
    assert [c.name for c in inbox.projects(s)] == ["Studies", "Atlas", "Canal", "Belongings"]


def test_a_group_on_the_page_and_changing_its_answer(web: Browser, s: Session, d: Demo) -> None:
    studies = d.place("Studies")
    for n in range(3):
        d.decided(d.file(f"Screenshot {n}.png", n * MINUTE), Outcome.UNATTRIBUTED)
    s.commit()
    page = web.get("/inbox")
    assert "3 files like Screenshot 0.png" in page
    assert page.count('class="item"') == 1
    assert page.count(" checked ") == 3
    files = " ".join(d.public(n) for n in (1, 2, 3))
    said = web.press("/inbox/answer", {"file": files, "answer": "none"})  # as the box sends it
    assert said["text"] == "3 files belong to no project."
    again = web.get(said["again"])
    assert "Change your last answer" in again and again.count(" checked ") == 3
    # Two of them get another answer, the third keeps the first one.
    change = {"file": [d.public(1), d.public(2)], "answer": d.public_project(studies)}
    assert web.press("/inbox/answer", change)["text"] == "2 files belong to Studies."
    assert "Screenshot 2.png" in web.get(said["again"])
    assert "2 files like" not in web.get(said["again"])
    web.press("/inbox/answer", {"file": d.public(3), "answer": "skip"})
    gone = web.client.get(said["again"], follow_redirects=False)
    assert (gone.status_code, gone.headers["location"]) == (303, "/inbox")


# ------------------------------------------------------------------ answers → reviews


def test_what_an_answer_means_for_each_decision(s: Session, d: Demo) -> None:
    a, b = d.project("Atlas"), d.project("Beacon")
    waits = d.file("waits")
    d.decided(waits, Outcome.UNSURE, (a, 0.5))
    sure = d.file("sure")
    d.decided(sure, Outcome.AUTO, (a, 0.9))

    def say(file: int, what: str) -> None:
        inbox.answer(s, [d.public(file)], what, ReviewVia.INBOX, NOW)

    say(waits, d.public_project(a))
    say(waits, inbox.NO_PROJECT)
    say(waits, inbox.SKIP)
    say(sure, d.public_project(a))
    say(sure, d.public_project(b))
    say(sure, inbox.NO_PROJECT)
    assert reviews(s) == [
        ("waits", "incorrect", a, "inbox"),
        ("waits", "correct", None, "inbox"),  # leaving it open was right
        ("waits", "skipped", None, "inbox"),
        ("sure", "correct", a, "inbox"),
        ("sure", "incorrect", b, "inbox"),
        ("sure", "incorrect", None, "inbox"),
    ]


def test_the_same_answer_twice_is_one_review(s: Session, d: Demo) -> None:
    a = d.project("Atlas")
    file = d.file("a")
    d.decided(file, Outcome.UNSURE, (a, 0.5))
    for _ in range(2):
        inbox.answer(s, [d.public(file)], d.public_project(a), ReviewVia.INBOX, NOW)
    assert len(reviews(s)) == 1


def test_a_decision_for_a_merged_project_is_right_for_the_new_one(s: Session, d: Demo) -> None:
    a, b = d.project("Atlas"), d.project("Beacon")
    file = d.file("a")
    d.decided(file, Outcome.AUTO, (a, 0.9))
    merge.merge(s, a, b, NOW)
    inbox.answer(s, [d.public(file)], d.public_project(b), ReviewVia.SEARCH, NOW)
    assert reviews(s) == [("a", "correct", a, "search")]
    with pytest.raises(MagnetError, match="does not exist"):
        inbox.answer(s, [d.public(file)], d.public_project(a), ReviewVia.SEARCH, NOW)


def test_answers_that_cannot_be_recorded(s: Session, d: Demo) -> None:
    undecided = d.public(d.file("a"))
    for files, said, why in (
        ([], inbox.SKIP, "selected"),
        (["nobody"], inbox.SKIP, "no such file"),
        ([undecided], inbox.SKIP, "no decision"),
        ([undecided], "nobody", "does not exist"),
        ([undecided], "", "does not exist"),
    ):
        with pytest.raises(MagnetError, match=why):
            inbox.answer(s, files, said, ReviewVia.INBOX, NOW)
    assert reviews(s) == []


def test_a_folder_is_left_out_without_its_guesses(s: Session, d: Demo) -> None:
    a = d.project("Atlas")
    pics = r"C:\Users\sam\Pictures"
    for name, folder, outcome in (
        ("1.jpg", pics, Outcome.UNATTRIBUTED),
        ("2.jpg", pics.upper(), Outcome.UNATTRIBUTED),
        ("guess.jpg", pics, Outcome.UNSURE),
        ("deeper.jpg", rf"{pics}\sub", Outcome.UNATTRIBUTED),
        ("other.jpg", r"C:\else", Outcome.UNATTRIBUTED),
    ):
        d.decided(d.file(name, folder=folder), outcome, *(((a, 0.4),) if name[0] == "g" else ()))
    [pictures] = inbox.inbox(s).folders
    assert pictures.files == 2
    done = inbox.leave_out_folder(s, pictures.like, NOW)
    assert done.files == 2
    assert {(n, v) for n, v, _, _ in reviews(s)} == {("1.jpg", "skipped"), ("2.jpg", "skipped")}
    assert inbox.waiting(s) == 3
    with pytest.raises(MagnetError, match="no such file"):
        inbox.leave_out_folder(s, "nobody", NOW)


# ------------------------------------------------------------------ the page


def test_the_page_shows_what_helps_to_remember(web: Browser, s: Session, d: Demo) -> None:
    a = d.project("Atlas")
    file = d.file(
        "report.pdf", 5 * MINUTE, window=("firefox.exe", "Pull requests"), host="github.com"
    )
    d.decided(file, Outcome.UNSURE, (a, 0.42))
    s.commit()
    page = web.get("/inbox")
    for text in (
        "report.pdf",
        "pdf · ",
        "today ",
        "Firefox",
        "Pull requests",
        "github.com",
        "0.42",
    ):
        assert text in page, text
    assert "Not sure, best guess Atlas (0.42)." in page
    assert "Code had it open" in page
    assert '<span class="badge" id="waiting">1</span>' in page
    keys = set(re.findall(r'data-key="(\w)"', page))
    assert {"1", "n", "x", "o"} <= keys


def test_names_and_titles_are_only_text(web: Browser, s: Session, d: Demo) -> None:
    evil = "<script>alert(1)</script>"
    d.project(f'"{evil}')
    d.decided(d.file(f"{evil}.pdf", window=("a.exe", evil)), Outcome.UNATTRIBUTED)
    s.commit()
    pages = [web.get("/inbox"), web.get(f"/files/{d.public(1)}")]
    for page in pages:
        assert "<script>alert" not in page
        assert page.count("&lt;script&gt;alert(1)") >= 3


def test_no_page_needs_inline_code(web: Browser, s: Session, d: Demo) -> None:
    d.decided(d.file("a"), Outcome.UNATTRIBUTED)
    atlas = d.project("Atlas", r"C:\work\atlas")
    d.decided(d.file("b"), Outcome.AUTO, (atlas, 0.9))
    s.commit()
    project, sample = f"/projects/{d.public_project(atlas)}", "/accuracy/sample?from=0"
    pages = ("/", "/inbox", "/search?q=a", "/projects", "/accuracy", "/settings")
    for path in (*pages, f"/files/{d.public(1)}", project, sample, "/nothing here"):
        page = web.get(path, 404 if path == "/nothing here" else 200)
        assert not re.search(r"\sstyle=|\son\w+=|<style|<script(?! src=\"/static/)", page), path
        assert not re.search(r"(?:src|href|action)=\"(?:https?:)?//", page), path


def test_an_answer_from_the_script(web: Browser, s: Session, d: Demo) -> None:
    a = d.project("Atlas")
    file = d.file("report.pdf")
    d.decided(file, Outcome.UNSURE, (a, 0.42))
    s.commit()
    said = {"file": d.public(file), "answer": d.public_project(a)}
    assert web.press("/inbox/answer", said) == {
        "ok": True,
        "text": "report.pdf belongs to Atlas.",
        "again": f"/inbox/again/{NOW}",
    }
    assert reviews(s) == [("report.pdf", "incorrect", a, "inbox")]
    assert "Nothing waits for you" in web.get("/inbox")
    problem = web.press("/inbox/answer", {"answer": "none"}, status=409)
    assert problem == {"ok": False, "text": "No file is selected"}


def test_an_answer_without_the_script(web: Browser, s: Session, d: Demo) -> None:
    for name in ("a.pdf", "b.pdf"):
        d.decided(d.file(name), Outcome.UNATTRIBUTED)
    s.commit()
    answer = web.post("/inbox/answer", {"file": [d.public(1), d.public(2)], "answer": "none"})
    assert (answer.status_code, answer.headers["location"]) == (303, "/inbox")
    assert "2 files belong to no project." in web.get("/inbox")
    assert "2 files" not in web.get("/inbox")  # said once
    assert [v for _, v, _, _ in reviews(s)] == ["correct", "correct"]
    times = set(s.scalars(select(ReviewRow.reviewed_at)))
    assert len(times) == 1  # one judgement (D23)


def test_a_project_from_the_long_list(web: Browser, s: Session, d: Demo) -> None:
    ids = [d.project(f"P{n:02}") for n in range(12)]
    d.decided(d.file("a.pdf"), Outcome.UNATTRIBUTED)
    s.commit()
    page = web.get("/inbox")
    assert page.count("<option") == 2 * 3  # for the file and for the selected ones
    chosen = {"file": d.public(1), "answer": "chosen", "project": d.public_project(ids[11])}
    assert web.press("/inbox/answer", chosen)["ok"]
    assert reviews(s) == [("a.pdf", "incorrect", ids[11], "inbox")]


def test_a_whole_folder_from_the_page(web: Browser, s: Session, d: Demo) -> None:
    for n in range(3):
        d.decided(d.file(f"{n}.jpg", n * DAY, folder=r"C:\pics"), Outcome.UNATTRIBUTED)
    s.commit()
    assert "Leave out 3 files" in web.get("/inbox")
    assert web.post("/inbox/leave-out-folder", {"like": d.public(1)}).status_code == 303
    assert "3 files are left out." in web.get("/inbox")


# ------------------------------------------------------------------ one file


def test_correcting_a_file(web: Browser, s: Session, d: Demo) -> None:
    a, b = d.project("Atlas"), d.project("Beacon")
    file = d.file("plan.pdf")
    d.decided(file, Outcome.AUTO, (a, 0.9))
    s.commit()
    here = f"/files/{d.public(file)}"
    assert "Assigned to Atlas (0.90)." in web.get(here)
    assert web.post(f"{here}/answer", {"answer": d.public_project(b)}).headers["location"] == here
    page = web.get(here)
    assert "Beacon <span" in page and "(you said so)" in page and "Change your answer" in page
    assert reviews(s) == [("plan.pdf", "incorrect", b, "search")]


def test_opening_uses_the_path_of_the_database(web: Browser, s: Session, d: Demo) -> None:
    file = d.file("plan.pdf")
    s.commit()
    here = f"/files/{d.public(file)}"
    web.press(f"{here}/open", {"path": r"C:\Windows\System32\cmd.exe"})
    web.press(f"{here}/folder")
    path = r"C:\Users\sam\Downloads\plan.pdf"
    assert web.shell.opened == [("file", path), ("in folder", path)]
    assert web.press("/files/nobody/open", status=409)["text"] == "No such file"
    assert web.client.get(f"{here}/open").status_code == 405  # a link cannot open it
    web.get("/files/nobody", code=404)
    web.get("/files/1", code=404)  # numbers are never shown nor accepted


def test_a_file_without_a_decision(web: Browser, s: Session, d: Demo) -> None:
    old = d.file("old.txt")
    s.get_one(FileRow, old).baseline = True
    s.commit()
    page = web.get(f"/files/{d.public(old)}")
    assert "it was here before Magnet" in page
    assert "/answer" not in page
    assert web.press(f"/files/{d.public(old)}/answer", {"answer": "none"}, status=409)


def test_verdicts_are_the_only_ones() -> None:
    assert {v.value for v in ReviewVerdict} == {"correct", "incorrect", "skipped"}
