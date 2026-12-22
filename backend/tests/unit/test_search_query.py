"""M4.4: a search finds the files that fit its filters and words."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from sqlalchemy import Engine, update
from sqlalchemy.orm import Session

from magnet.attribution import explanations
from magnet.attribution.types import Candidate, Decision, Evidence, Family, Outcome
from magnet.core.clock import datetime_to_ms
from magnet.core.observations import ContextEvent
from magnet.database.models import (
    AttributionOutcome,
    AttributionRow,
    ContextLogRow,
    FileEventSource,
    FileEventType,
    FileRow,
    FileStatus,
    OriginSource,
    ProjectPathRow,
    ReviewVerdict,
    ReviewVia,
)
from magnet.database.repositories import attributions
from magnet.database.repositories import files as repo
from magnet.database.repositories.files import FileFacts, OriginData
from magnet.projects import registry
from magnet.projects.merge import merge
from magnet.projects.registry import ProjectChange
from magnet.search import index
from magnet.search.parser import APPS, SCREENSHOT, AppFilter, parse
from magnet.search.query import FoundFile, SearchResult, find, known_apps, search

TUESDAY = date(2026, 12, 22)
HOUR = 3_600_000
DOWNLOADS = r"C:\Users\sam\Downloads"
ATLAS = r"C:\work\Atlas"


def at(month: int, day: int, hour: int = 12) -> int:
    return datetime_to_ms(datetime(2026, month, day, hour, tzinfo=UTC))


NOW = at(12, 22)


@pytest.fixture
def s(engine: Engine) -> Iterator[Session]:
    with Session(engine) as session:
        yield session


def record(
    s: Session,
    name: str,
    file_type: str | None = None,
    *origins: OriginData,
    ts: int = NOW,
    folder: str = DOWNLOADS,
    window: tuple[str, str] | None = None,  # process, title
    **facts: Any,
) -> int:
    if window:
        s.add(
            ContextLogRow(
                ts=ts - 1,
                event=ContextEvent.FOREGROUND,
                process_name=window[0],
                window_title=window[1],
            )
        )
    path = rf"{folder}\{name}"
    file = FileFacts(path=path, ts=ts, size=1, file_type=file_type, origins=origins, **facts)
    file_id = repo.record_present(s, file, FileEventType.CREATED, FileEventSource.WATCHER)
    index.update(s, file_id)
    return file_id


def zone(host: str, zone_id: int = 3) -> OriginData:
    return OriginData(OriginSource.ZONE_IDENTIFIER, zone_id=zone_id, host_url=f"https://{host}/x")


def project(s: Session, name: str, *folders: str, aliases: tuple[str, ...] = ()) -> int:
    change = ProjectChange(
        name=name, add_paths=[(f, None) for f in folders], add_aliases=list(aliases)
    )
    return registry.add(s, change, NOW)


def decide(s: Session, file_id: int, outcome: Outcome, project_id: int | None = None) -> int:
    evidence = (
        Evidence(project_id or 1, Family.DIRECT, 0.85, "Code had it open", window_title="app.py"),
    )
    d = Decision(
        outcome,
        "test-1",
        NOW,
        project_id=project_id if outcome is Outcome.AUTO else None,
        candidates=(Candidate(project_id, 0.85, evidence),) if project_id else (),
    )
    return attributions.add(
        s,
        attributions.NewAttribution(
            file_id=file_id,
            outcome=AttributionOutcome(outcome.value),
            project_id=d.project_id,
            score=0.85 if project_id else 0.0,
            margin=0.0,
            candidates_json=explanations.to_json(d),
            checks_json=None,
            engine_version="test-1",
            context_as_of=NOW,
            learned_as_of=None,
            decided_at=NOW,
            has_titles=True,
        ),
    )


def review(s: Session, decision: int, verdict: ReviewVerdict, project_id: int | None) -> None:
    attributions.review(s, decision, verdict, project_id, ReviewVia.INBOX, NOW)


def run(s: Session, text: str, **options: Any) -> SearchResult:
    return find(s, parse(text, TUESDAY), tz=UTC, **options)


def ids(s: Session, text: str, **options: Any) -> list[int]:
    result = run(s, text, **options)
    assert result.total == len(result.files)
    return sorted(f.id for f in result.files)


def only(s: Session, text: str) -> FoundFile:
    (file,) = run(s, text).files
    return file


# ------------------------------------------------------------------ filters


def test_the_example_of_the_spec(s: Session) -> None:
    stm = project(s, "Smart Task Manager", aliases=("STM",))
    wanted = record(s, "plan.pdf", "pdf", ts=at(12, 16))
    others = [
        record(s, "plan.docx", "document", ts=at(12, 16)),
        record(s, "old.pdf", "pdf", ts=at(12, 13)),
        record(s, "new.pdf", "pdf", ts=at(12, 21)),
    ]
    for f in (wanted, *others):
        decide(s, f, Outcome.AUTO, stm)
    record(s, "no project.pdf", "pdf", ts=at(12, 16))
    result = run(s, "PDFs from last week project:STM")
    assert [f.id for f in result.files] == [wanted]
    assert result.projects == {"STM": ("Smart Task Manager",)}


def test_types(s: Session) -> None:
    pdf, image = record(s, "a.pdf", "pdf"), record(s, "b.png", "image")
    shot = record(s, "c.png", "image", OriginData(OriginSource.SCREENSHOT, raw={}))
    assert ids(s, "pdfs") == [pdf]
    assert ids(s, "images") == [image, shot]
    assert ids(s, "screenshots") == [shot]
    assert ids(s, "PDFs and screenshots") == [pdf, shot]  # one kind of filter: either
    assert only(s, "screenshots").type == SCREENSHOT


def test_sources(s: Session) -> None:
    a = record(s, "a.zip", None, zone("codeload.github.com"))
    b = record(s, "b.zip", None, zone("github.com"))
    c = record(s, "c.zip", None, zone("notgithub.com"))
    d = record(s, "d.zip", None, zone("github.com.evil.org"))
    record(s, "e.zip", None, zone("intranet.local", zone_id=1))
    record(s, "f.zip")
    assert ids(s, "downloads") == [a, b, c, d]
    assert ids(s, "from github.com") == [a, b]
    assert ids(s, "from codeload.github.com") == [a]
    assert ids(s, "from github.com from notgithub.com") == [a, b, c]
    assert only(s, "from codeload.github.com").domains == ("codeload.github.com",)
    # GitHub serves its files from this address too (as in attribution, D32).
    g = record(s, "g.exe", None, zone("release-assets.githubusercontent.com"))
    assert ids(s, "from github.com") == [a, b, g]


def test_the_app_in_front_at_arrival(s: Session) -> None:
    a = record(s, "logo.png", "image", window=("Photoshop.exe", "logo.psd"))
    b = record(s, "main.py", "code", window=("Code.exe", "main.py - atlas"))
    assert ids(s, "in Photoshop") == [a]
    assert ids(s, "while in VS Code") == [b]
    assert ids(s, "logo in VS Code") == []
    file = only(s, "in photoshop")
    assert (file.app, file.title) == ("photoshop.exe", "logo.psd")


def test_dates_are_days_of_arrival(s: Session) -> None:
    before = record(s, "a", ts=at(12, 20, 23) + HOUR - 1)
    first = record(s, "b", ts=at(12, 21, 0))
    last = record(s, "c", ts=at(12, 21, 23) + HOUR - 1)
    after = record(s, "d", ts=at(12, 22, 0))
    assert ids(s, "yesterday") == [first, last]
    assert ids(s, "yesterday today") == [first, last, after]
    assert ids(s, "20 december") == [before]


def test_a_file_from_before_magnet_has_the_day_it_was_created(s: Session) -> None:
    old = record(s, "old.txt", baseline=True, fs_created_at=at(10, 5))
    unknown = record(s, "unknown.txt", baseline=True)
    # A new file can be a copy of an old one: then its arrival counts.
    new = record(s, "new.txt", fs_created_at=at(10, 5))
    assert ids(s, "in october") == [old]
    assert ids(s, "today") == [unknown, new]
    file = only(s, "in october")
    assert (file.arrived_at, file.baseline) == (at(10, 5), True)


def test_status_and_outcome(s: Session) -> None:
    here, gone = record(s, "here.txt"), record(s, "gone.txt")
    s.execute(update(FileRow).where(FileRow.id == gone).values(status=FileStatus.MISSING))
    atlas = project(s, "Atlas")
    decide(s, here, Outcome.UNSURE, atlas)
    decide(s, here, Outcome.AUTO, atlas)  # replaces the first
    assert ids(s, "", statuses=[FileStatus.MISSING]) == [gone]
    assert ids(s, "", statuses=list(FileStatus)) == [here, gone]
    assert ids(s, "", outcomes=[AttributionOutcome.AUTO]) == [here]
    assert ids(s, "", outcomes=[AttributionOutcome.UNSURE]) == []
    file = only(s, "gone")
    assert (file.status, file.path) == (FileStatus.MISSING, rf"{DOWNLOADS}\gone.txt")


# ------------------------------------------------------------------ words


def test_every_word_must_be_somewhere(s: Session) -> None:
    a = record(s, "invoice_final.docx", None, zone("bank.example.com"))
    b = record(s, "Invoice draft.docx", window=("Code.exe", "Final notes"))
    assert ids(s, "INVOICE") == [a, b]
    assert ids(s, "final invoice") == [a, b]  # in the name, or in the title
    assert ids(s, "invoice example.com") == [a]
    assert ids(s, '"invoice draft"') == [b]
    assert ids(s, '"draft invoice"') == []
    assert ids(s, "invoice missing") == []


def test_words_too_short_for_the_index(s: Session) -> None:
    a, b = record(s, "CV_2026.pdf", "pdf"), record(s, "100%.txt")
    c = record(s, "e\u0301t.txt")  # two letters and an accent of its own
    assert ids(s, "cv") == [a]
    assert ids(s, "cv 2026") == [a]
    assert ids(s, "0%") == [b]  # "%" and "_" mean themselves
    assert ids(s, "v_") == [a]
    assert ids(s, "ét") == [c] and ids(s, "e\u0301t") == [c]


@pytest.mark.parametrize(
    "text", ['"a OR b"', "NOT", "names:x", "x*", "^abc", "(abc", "a\0bcd", "'"]
)
def test_signs_of_the_index_are_only_text(s: Session, text: str) -> None:
    record(s, "file.txt")
    assert ids(s, text) == []


@settings(suppress_health_check=[HealthCheck.function_scoped_fixture], deadline=None)
@given(st.text(max_size=30))
def test_any_text_can_be_searched(s: Session, text: str) -> None:
    run(s, text)


# ------------------------------------------------------------------ projects


def test_what_the_user_said_then_the_decision_then_the_folder(s: Session) -> None:
    atlas, harbor = project(s, "Atlas", ATLAS), project(s, "Harbor")
    auto = record(s, "auto.txt")
    decide(s, auto, Outcome.AUTO, harbor)
    unsure = record(s, "unsure.txt")
    decide(s, unsure, Outcome.UNSURE, harbor)
    in_folder = record(s, "in folder.txt", folder=ATLAS + r"\docs")
    next_to_it = record(s, "next.txt", folder=ATLAS + "-old")
    corrected = record(s, "corrected.txt", folder=ATLAS)
    review(s, decide(s, corrected, Outcome.AUTO, atlas), ReviewVerdict.INCORRECT, harbor)
    refused = record(s, "refused.txt", folder=ATLAS)
    review(s, decide(s, refused, Outcome.AUTO, atlas), ReviewVerdict.INCORRECT, None)
    none = record(s, "none.txt", folder=ATLAS)
    review(s, decide(s, none, Outcome.UNATTRIBUTED), ReviewVerdict.CORRECT, None)
    skipped = record(s, "skipped.txt")
    review(s, decide(s, skipped, Outcome.AUTO, atlas), ReviewVerdict.SKIPPED, None)

    assert ids(s, "project:atlas") == [in_folder, skipped]
    assert ids(s, "project:Harbor") == [auto, corrected]
    assert ids(s, "project:atlas project:harbor") == [auto, in_folder, corrected, skipped]
    said = {f.id: (f.project, f.reviewed) for f in run(s, "").files}
    assert said == {
        auto: ("Harbor", False),
        unsure: (None, False),
        in_folder: ("Atlas", False),
        next_to_it: (None, False),
        corrected: ("Harbor", True),
        refused: (None, True),
        none: (None, True),
        skipped: ("Atlas", False),
    }


def test_a_later_review_counts(s: Session) -> None:
    atlas, harbor = project(s, "Atlas"), project(s, "Harbor")
    f = record(s, "a.txt")
    decision = decide(s, f, Outcome.AUTO, atlas)
    review(s, decision, ReviewVerdict.INCORRECT, harbor)
    review(s, decision, ReviewVerdict.CORRECT, atlas)
    assert ids(s, "project:atlas") == [f] and ids(s, "project:harbor") == []


def test_a_project_inside_another(s: Session) -> None:
    project(s, "Atlas", ATLAS)
    project(s, "Web", ATLAS + r"\web")
    project(s, "Disk", "D:\\")
    a = record(s, "a.txt", folder=ATLAS)
    b = record(s, "b.txt", folder=ATLAS + r"\web\src")
    c = record(s, "c.txt", folder=r"D:\data")
    assert ids(s, "project:atlas") == [a]
    assert ids(s, "project:web") == [b]
    assert ids(s, "project:disk") == [c]


def test_a_search_and_its_results_agree_on_the_project(s: Session) -> None:
    folders = [ATLAS, ATLAS + r"\web", ATLAS + r"\web\api", ATLAS + r"\web\api\old", r"C:\work"]
    a, b, c = (project(s, name) for name in "ABC")
    for owner, folder in zip((a, b, a, c, b), folders, strict=True):
        s.add(ProjectPathRow(project_id=owner, path=folder))
    s.flush()
    for i, folder in enumerate([*folders, ATLAS + r"\webshop", DOWNLOADS]):
        record(s, f"{i}-undecided.txt", folder=folder)
        decide(s, record(s, f"{i}-auto.txt", folder=folder), Outcome.AUTO, c)
        decide(s, record(s, f"{i}-unsure.txt", folder=folder), Outcome.UNSURE, c)
        refused = decide(s, record(s, f"{i}-refused.txt", folder=folder), Outcome.AUTO, a)
        review(s, refused, ReviewVerdict.INCORRECT, None)
    files = run(s, "").files
    assert {f.project for f in files} == {"A", "B", "C", None}
    for name in "ABC":
        assert ids(s, f"project:{name}") == sorted(f.id for f in files if f.project == name)


def test_a_merged_project_counts_for_the_one_it_is_part_of(s: Session) -> None:
    old, new = project(s, "Old", aliases=("OLD1",)), project(s, "New")
    f = record(s, "a.txt")
    decide(s, f, Outcome.AUTO, old)
    merge(s, old, new, NOW)
    s.flush()
    for name in ("new", "old", "old1"):  # its names are now names of the other
        result = run(s, f"project:{name}")
        assert [x.id for x in result.files] == [f]
        assert result.projects == {name: ("New",)}
    file = only(s, "project:new")
    assert file.project == "New"
    assert file.explanation is not None and "Assigned to New" in file.explanation


def test_an_alias_can_be_shared_and_a_name_unknown(s: Session) -> None:
    a = project(s, "Atlas", aliases=("client.example.com",))
    b = project(s, "Harbor", aliases=("client.example.com",))
    f, g = record(s, "a.txt"), record(s, "b.txt")
    decide(s, f, Outcome.AUTO, a)
    decide(s, g, Outcome.AUTO, b)
    result = run(s, "project:client.example.com project:nobody")
    assert result.projects == {"client.example.com": ("Atlas", "Harbor"), "nobody": ()}
    assert sorted(x.id for x in result.files) == [f, g]
    unknown = run(s, "project:nobody")
    assert (unknown.total, unknown.files, unknown.projects) == (0, (), {"nobody": ()})


# ------------------------------------------------------------------ results


def test_newest_first_and_the_total_is_of_all(s: Session) -> None:
    files = [record(s, f"note-{i}.txt", ts=NOW + i % 3) for i in range(7)]
    newest = sorted(files, key=lambda f: (files.index(f) % 3, f), reverse=True)
    result = run(s, "note", limit=3)
    assert ([f.id for f in result.files], result.total) == (newest[:3], 7)
    assert run(s, "nothing").total == 0


def test_one_line_explanations(s: Session) -> None:
    atlas = project(s, "Atlas", ATLAS)
    decide(s, record(s, "auto.txt"), Outcome.AUTO, atlas)
    decide(s, record(s, "nothing.txt"), Outcome.UNATTRIBUTED)
    record(s, "undecided.txt")
    record(s, "inside.txt", folder=ATLAS)
    review(s, decide(s, record(s, "yes.txt"), Outcome.AUTO, atlas), ReviewVerdict.CORRECT, atlas)
    review(s, decide(s, record(s, "no.txt"), Outcome.UNATTRIBUTED), ReviewVerdict.CORRECT, None)
    damaged = decide(s, record(s, "damaged.txt"), Outcome.AUTO, atlas)
    s.get_one(AttributionRow, damaged).candidates_json = "{}"
    said = {f.name: f.explanation for f in run(s, "").files}
    assert said == {
        "auto.txt": 'Assigned to Atlas (0.85). Code had it open: "app.py" (direct, 0.85).',
        "nothing.txt": "No project found: nothing pointed to any project.",
        "undecided.txt": None,
        "inside.txt": "It is in the folder of Atlas.",
        "yes.txt": "You said so.",
        "no.txt": "You said it belongs to no project.",
        "damaged.txt": None,
    }
    file = only(s, "auto")
    assert (file.outcome, file.score) == (AttributionOutcome.AUTO, 0.85)


def test_a_file_without_an_index_row_is_found_by_its_other_filters(s: Session) -> None:
    facts = FileFacts(path=rf"{DOWNLOADS}\a.pdf", ts=NOW, size=1, file_type="pdf")
    f = repo.record_present(s, facts, FileEventType.CREATED, FileEventSource.WATCHER)
    file = only(s, "PDFs from today")
    assert (file.id, file.app, file.title, file.domains) == (f, None, None, ())


def test_the_apps_of_this_pc_are_known(s: Session) -> None:
    f = record(s, "model.bpm", window=("BizagiModeler.exe", "Order process"))
    record(s, "x.py", window=("Code.exe", "x"))
    record(s, "y.txt", window=(".exe", "y"))
    apps = known_apps(s)
    assert apps["bizagimodeler"] == ("bizagimodeler.exe",)
    assert set(apps) == {*APPS, "bizagimodeler"}  # "code" stays the type (D41)
    result = search(s, "in BizagiModeler", TUESDAY)
    assert result.query.filters == (AppFilter("bizagimodeler", ("bizagimodeler.exe",)),)
    assert [x.id for x in result.files] == [f]
