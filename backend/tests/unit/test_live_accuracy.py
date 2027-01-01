"""M5.6: how often Magnet is right, from the user's answers; the page and ``evaluate.py``
must show the same numbers (GATE M5)."""

from __future__ import annotations

import html
import importlib.util
import re
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from magnet.attribution import Outcome
from magnet.attribution.decision import MagnetEngine
from magnet.core.clock import FakeClock
from magnet.database.models import AttributionRow, FileRow, ReviewRow, ReviewVia
from magnet.engine import inbox
from magnet.engine.decisions import LiveAttribution
from magnet.engine.focus import choose
from magnet.evaluation.evaluate import evaluate
from magnet.evaluation.labels import Label, eligible, with_answers
from magnet.evaluation.live import Live, format_live, measure, sample
from magnet.evaluation.metrics import Ratio
from magnet.projects import folders, merge
from tests.demo import DAY, DOWNLOADS, HOUR, MINUTE, Demo, fill
from tests.web import NOW, Browser

WATCHED = [DOWNLOADS]


@pytest.fixture(autouse=True)
def _folders(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(folders, "watched", lambda _: WATCHED)


def say(s: Session, *files: int, project: int | str, at: int = NOW, via: str = "inbox") -> None:
    d = Demo(s, NOW)
    said = project if isinstance(project, str) else d.public_project(project)
    inbox.answer(s, [d.public(f) for f in files], said, ReviewVia(via), at)


def counted(r: Ratio) -> tuple[float, float]:
    return round(r.hits, 6), round(r.total, 6)


def world(s: Session, d: Demo) -> tuple[int, int]:
    """Every case there is, small enough to count by hand."""
    a = d.project("Atlas", r"C:\work\atlas")
    b = d.project("Harbor")
    d.window(NOW - 3 * DAY, "Code.exe", "x")
    d.window(NOW - DAY, "Code.exe", "y")

    def file(n: int, outcome: Outcome, *scores: tuple[int, float], **more: Any) -> int:
        f = d.file(f"file{n}.pdf", n * HOUR, **more)
        d.decided(f, outcome, *scores)
        return f

    right = file(1, Outcome.AUTO, (a, 0.9), host="github.com")
    wrong = file(2, Outcome.AUTO, (a, 0.65), (b, 0.3))
    nothing = file(3, Outcome.AUTO, (b, 0.95))
    file(4, Outcome.AUTO, (b, 0.7))  # nobody checked it
    left_out = file(5, Outcome.AUTO, (a, 0.8))
    offered = file(6, Outcome.UNSURE, (a, 0.5), (b, 0.45))
    missed = file(7, Outcome.UNATTRIBUTED)
    none = file(8, Outcome.UNATTRIBUTED)
    file(9, Outcome.UNATTRIBUTED)
    easy = file(10, Outcome.AUTO, (a, 1.0), folder=r"C:\work\atlas\docs")
    file(11, Outcome.AUTO, (a, 1.0), folder=r"C:\work\atlas\docs")
    say(s, right, project=a, via="sample")
    say(s, wrong, project=b, at=NOW - 5)
    say(s, wrong, project=a, at=NOW - 9)  # an older answer does not count
    say(s, nothing, project="none", at=NOW - 1)
    say(s, left_out, project="skip")
    say(s, offered, project=b, at=NOW - 2)
    say(s, missed, project=a, at=NOW - 3)
    say(s, none, project="none", at=NOW - 4)
    say(s, easy, project=a, at=NOW - 6)
    s.commit()
    return a, b


def test_counted_by_hand(s: Session, d: Demo) -> None:
    a, b = world(s, d)
    live = measure(s, WATCHED)
    m = live.metrics
    # Outside project folders: files 1, 2, 3, 4 automatic; 6, 7, 8, 9 not; 5 left out.
    assert counted(m.precision) == (1, 3)  # 1 right, 2 corrected, 3 has no project
    assert counted(m.auto_rate) == (4, 8)
    assert counted(m.inbox_rate) == (4, 8)
    assert counted(m.inbox_recall) == (1, 2)  # 6 was offered, 7 was not; 8 has no project
    assert (m.inbox_files, m.active_days) == (4, 0)
    assert counted(m.in_project_precision) == (1, 1)
    assert {k: counted(v) for k, v in m.by["project"].items()} == {str(a): (1, 2), str(b): (0, 1)}
    assert {k: counted(v) for k, v in m.by["origin"].items()} == {
        "zone_identifier": (1, 1),
        "none": (0, 2),
    }
    assert counted(m.calibration["0.90-1.00"]) == (1, 2)
    assert (live.sampled, live.unchecked, live.unchecked_inside) == (1, 1, 1)
    assert not m.precision_proven


def test_a_decision_nobody_checked_is_never_right(s: Session, d: Demo) -> None:
    a = d.project("Atlas")
    for n in range(3):
        d.decided(d.file(f"{n}.pdf", n * HOUR), Outcome.AUTO, (a, 0.9))
    m = measure(s, WATCHED).metrics
    assert m.precision.value is None and counted(m.auto_rate) == (3, 3)


def test_files_answered_together_are_one_judgement(s: Session, d: Demo) -> None:
    a, b = d.project("Atlas"), d.project("Harbor")
    files = [d.file(f"{n}.pdf", n * HOUR) for n in range(5)]
    for f in files:
        d.decided(f, Outcome.AUTO, (a, 0.9))
    say(s, *files[:4], project=b)
    say(s, files[4], project=a, at=NOW - 1)
    m = measure(s, WATCHED).metrics
    assert counted(m.precision) == (1, 2) and m.precision.files == 5
    # Nobody answered these, but they came together: also one.
    late = [d.file(f"photo{n}.jpg", DAY - n, folder=DOWNLOADS + r"\trip") for n in range(4)]
    for f in late:
        d.decided(f, Outcome.UNATTRIBUTED)
    assert counted(measure(s, WATCHED).metrics.auto_rate) == (2, 3)


def test_a_merged_project_counts_for_the_other(s: Session, d: Demo) -> None:
    a, b, c = d.project("Atlas"), d.project("Atlas old"), d.project("Harbor")
    sure = d.file("sure.pdf", HOUR)
    d.decided(sure, Outcome.AUTO, (b, 0.9), (a, 0.5))
    open_ = d.file("open.pdf", 2 * HOUR)
    d.decided(open_, Outcome.UNSURE, (c, 0.5), (b, 0.4))
    say(s, sure, project=b)
    say(s, open_, project=a, at=NOW - 1)
    merge.merge(s, b, a, NOW)
    live = measure(s, WATCHED)
    assert counted(live.metrics.precision) == (1, 1)
    assert counted(live.metrics.inbox_recall) == (1, 1)
    assert list(live.metrics.by["project"]) == [str(a)]
    assert "Atlas  " in format_live(live)


def test_a_decision_whose_reasons_are_gone_still_counts(s: Session, d: Demo) -> None:
    a = d.project("Atlas")
    f = d.file("a.pdf")
    row = s.get_one(AttributionRow, d.decided(f, Outcome.AUTO, (a, 0.9)))
    row.candidates_json = '{"format": null, "unreadable": true}'
    say(s, f, project=a)
    m = measure(s, WATCHED).metrics
    assert counted(m.precision) == (1, 1) and m.by["family"] == {}


def test_answers_are_labels_too(s: Session, d: Demo) -> None:
    a, _b = world(s, d)
    atlas = d.public_project(a)
    made = {
        d.public(1): Label(None, NOW + 1),
        d.public(2): Label(None, 5),
        d.public(9): Label(None, 5),
    }
    made[d.public(5)] = Label(atlas, 5)
    labels = with_answers(s, made)
    assert labels[d.public(1)] == Label(None, NOW + 1)  # labelled after the answer
    assert labels[d.public(2)].project == d.public_project(2)  # answered after the label
    assert labels[d.public(9)] == Label(None, 5)
    assert d.public(5) not in labels  # left out later
    assert d.public(5) not in {i.public_id for i in eligible(s)}
    assert len(labels) == 8


# ------------------------------------------------------------------ the page = evaluate.py


def script() -> ModuleType:
    path = Path(__file__).parents[2] / "scripts" / "evaluate.py"
    spec = importlib.util.spec_from_file_location("evaluate_script", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def table(page: str) -> list[list[str]]:
    rows = re.findall(r"<tr[^>]*>(.*?)</tr>", page, re.S)
    cells = [re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, re.S) for row in rows]
    return [[html.unescape(re.sub(r"<[^>]+>", "", c)).strip() for c in row] for row in cells]


def test_the_page_shows_the_numbers_of_evaluate_py(
    web: Browser,
    s: Session,
    d: Demo,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    world(s, d)
    monkeypatch.setenv("MAGNET_DATA_DIR", str(web.services.settings.data_dir))
    assert script().main(["--live"]) == 0
    printed = capsys.readouterr().out
    lines = dict(re.findall(r"^ *(\S.*?) {2,}(\S.*?)(?: {2,}target.*| \[.*)?$", printed, re.M))
    page = web.get("/accuracy")
    rows = {row[0]: row[1:4] for row in reversed(table(page))}  # the first of each name

    def same(printed_as: str, on_page: str) -> None:
        value, counted, spread = rows[on_page]
        assert lines[printed_as] == f"{value}  ({counted}, 95% range {spread})", on_page

    same("Automatic precision", "Automatic decisions that were right")
    same("Automatic rate", "Files placed automatically")
    same("Inbox rate", "Files left for the inbox")
    assert "Inbox recall (top 3)  50.0%  (1 of 2, 95% range 9% to 91%)" in printed
    assert rows["Inbox files whose project was in the first 3 guesses"] == [
        "50.0%",
        "1 of 2",
        "9% to 91%",
    ]
    same("0.90-1.00", "0.90-1.00")
    same("Atlas", "Atlas")
    same("Harbor", "Harbor")
    same("pdf", "pdf")
    same("direct", "the window in front")
    same("zone_identifier", "a download")
    assert "not counted above): 100.0%  (1 of 1, 95% range 21% to 100%)" in printed
    inside = table(page.split("Inside project folders")[1])[1]
    assert inside[1:4] == ["100.0%", "1 of 1", "21% to 100%"]


def test_a_replay_of_the_same_files_gives_the_same_numbers(s: Session, d: Demo) -> None:
    """The live decisions and ``evaluate.py`` without ``--live`` are the same engine."""
    a = d.project("Atlas", r"C:\work\atlas", aliases=("atlas-web",))
    b = d.project("Harbor", r"C:\work\harbor", aliases=("harbor.example.com",))
    clock = FakeClock(NOW)
    decide = LiveAttribution(5 * MINUTE, clock)
    windows = [
        ("Code.exe", "app.py - atlas-web - Visual Studio Code"),
        ("chrome.exe", "Berths - Harbor"),
        ("firefox.exe", "Something else"),
    ]
    files = []
    for n in range(24):
        ago = (30 - n) * 3 * HOUR
        if n % 3 == 0:  # a second clue next to the window (D64)
            choose(s, a, NOW - ago - MINUTE)
        f = d.file(
            f"thing{n}.pdf",
            ago,
            window=windows[n % 3],
            host="harbor.example.com" if n % 4 == 1 else None,
            folder=r"C:\work\atlas\in" if n % 11 == 5 else DOWNLOADS,
        )
        assert decide(s, f) is not None
        files.append(f)
    for n, f in enumerate(files):
        if n % 5 != 4:
            say(s, f, project=(a, b, "none", "skip")[(n // 2) % 4], at=NOW + n)
    s.flush()
    live = measure(s, WATCHED)
    run = evaluate(
        s, MagnetEngine(), with_answers(s, {}), idle_threshold_ms=5 * MINUTE, watched=WATCHED
    )
    assert run.metrics.to_json() == live.metrics.to_json()
    assert live.metrics.precision.total > 3 and live.metrics.active_days > 1


# ------------------------------------------------------------------ the sample


def test_a_sample_stays_the_same_while_it_is_checked(s: Session, d: Demo) -> None:
    a = d.project("Atlas", r"C:\work\atlas")
    files = [d.file(f"{n}.pdf", (n + 1) * HOUR) for n in range(40)]
    for f in files:
        d.decided(f, Outcome.AUTO, (a, 0.9))
    easy = d.file("easy.pdf", HOUR, folder=r"C:\work\atlas")
    d.decided(easy, Outcome.AUTO, (a, 1.0))
    d.decided(d.file("open.pdf", HOUR), Outcome.UNATTRIBUTED)
    say(s, *files[:5], project=a, at=NOW - 1)

    first = sample(s, NOW)
    assert first.size == len(first.left) == 10
    assert not set(first.left) & {*files[:5], easy}
    assert sample(s, NOW) == first
    say(s, first.left[3], project=a, at=NOW + 5, via="sample")
    later = s.get_one(AttributionRow, d.decided(d.file("later.pdf"), Outcome.AUTO, (a, 0.9)))
    later.decided_at = NOW + 6
    then = sample(s, NOW)
    assert then.size == 10 and then.left == first.left[:3] + first.left[4:]
    assert set(sample(s, NOW + 7).left) != set(first.left)
    assert sample(s, NOW, inside=True).left == (easy,)


def test_every_file_can_be_picked(s: Session, d: Demo) -> None:
    a = d.project("Atlas")
    files = [d.file(f"{n}.pdf", (n + 1) * HOUR) for n in range(20)]
    for f in files:
        d.decided(f, Outcome.AUTO, (a, 0.9))
    times = dict.fromkeys(files, 0)
    for n in range(200):
        for f in sample(s, NOW + n).left:
            times[f] += 1
    # 100 times each on average; far outside this range would be no random choice
    assert min(times.values()) > 60 and max(times.values()) < 140


def test_checking_a_sample_on_the_page(web: Browser, s: Session, d: Demo) -> None:
    a, b = d.project("Atlas"), d.project("Harbor")
    for n in range(3):
        d.decided(d.file(f"{n}.pdf", (n + 1) * HOUR), Outcome.AUTO, (a, 0.9))
    s.commit()
    assert 'href="/accuracy/sample">Check 3 at random' in web.get("/accuracy")
    here = web.client.get("/accuracy/sample").headers["location"]
    assert here == f"/accuracy/sample?from={NOW}"
    page = web.get(here)
    files = re.findall(r'data-file="([^"]+)"', page)
    assert len(files) == 3 and "checkbox" not in page
    assert re.search(r'<button name="answer" value="(\S+)" data-key="1" class="best">', page)
    web.press(here, {"file": files[0], "answer": d.public_project(a)})
    web.press(here, {"file": files[1], "answer": d.public_project(b)})
    assert web.press(here, {"file": files[1], "answer": "?"}, status=409)
    assert re.findall(r'data-file="([^"]+)"', web.get(here)) == files[2:]
    answer = web.post(here, {"file": files[2], "answer": "none"})
    assert answer.headers["location"] == here
    last = s.scalars(select(FileRow.original_name).where(FileRow.public_id == files[2])).one()
    page = web.get(here)
    assert "All 3 are checked." in page and f"{last} belongs to no project." in page
    assert f"{last} belongs to no project." not in web.get(here)  # said once
    s.commit()
    assert {r.via for r in s.scalars(select(ReviewRow))} == {ReviewVia.SAMPLE}
    page = web.get("/accuracy")
    assert ["Automatic decisions that were right", "33.3%", "1 of 3", "6% to 79%"] in [
        row[:4] for row in table(page)
    ]
    assert "Check" not in page.split("Outside project folders")[0].split("<h1>")[1]
    names = [row for row in table(page.split("Wrong automatic decisions")[1])]
    assert sorted(row[1:] for row in names[1:]) == [["Atlas", "Harbor"], ["Atlas", "no project"]]
    for wrong in ("x", str(NOW + 5), "-1", ""):
        assert web.client.get("/accuracy/sample", params={"from": wrong}).status_code == 303


def test_the_page_without_any_answer(web: Browser, s: Session, d: Demo) -> None:
    assert "no data yet" in web.get("/accuracy")
    fill(s, NOW)
    s.commit()
    page = web.get("/accuracy")
    assert "0 automatic decisions are checked, 3 not yet." in page
    assert "Check 10 of the 15 not checked" in page
    assert not re.search(r"\sstyle=|\son\w+=|<style|<script(?! src=\"/static/)", page)
    files = s.scalars(select(FileRow)).all()
    assert not any(f.original_name in page for f in files)


def test_live_is_what_is_printed(s: Session, d: Demo) -> None:
    world(s, d)
    live: Live = measure(s, WATCHED)
    text = format_live(live)
    assert "What Magnet decided, judged by your answers: 10 files" in text
    assert "outside project folders: 3 checked (1 picked at random), 1 not checked" in text
    assert "Wrong automatic decisions (2 files)" in text
