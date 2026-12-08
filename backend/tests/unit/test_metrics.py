"""M2.4: metrics checked against numbers worked out by hand."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from magnet.attribution import (
    AttributionInputs,
    Candidate,
    Decision,
    Evidence,
    Family,
    Outcome,
)
from magnet.core.observations import ContextEvent
from magnet.database.models import ContextLogRow, FileEventSource, FileEventType, FileRow
from magnet.database.repositories import files as files_repo
from magnet.evaluation.evaluate import InboxEngine, evaluate, format_report, run_to_json, save_run
from magnet.evaluation.labels import Label
from magnet.evaluation.metrics import Judged, band, compute, wilson
from magnet.evaluation.replay import ReplayError
from magnet.projects import registry
from magnet.projects.registry import ProjectChange


@pytest.mark.parametrize(
    ("hits", "total", "low", "high"),
    [
        (8, 10, 0.4902, 0.9433),  # textbook values
        (0, 10, 0.0, 0.2775),
        (10, 10, 0.7225, 1.0),
        (170, 200, 0.7939, 0.8929),
    ],
)
def test_wilson(hits: int, total: int, low: float, high: float) -> None:
    got = wilson(hits, total)
    assert got is not None
    assert got == (pytest.approx(low, abs=1e-3), pytest.approx(high, abs=1e-3))


def test_wilson_without_data() -> None:
    assert wilson(0, 0) is None


# ------------------------------------------------------------------ compute


def auto(project: int, score: float = 0.8, family: Family = Family.DIRECT) -> Decision:
    e = Evidence(project, family, score, "r")
    return Decision(
        Outcome.AUTO, "t", 0, project_id=project, candidates=(Candidate(project, score, (e,)),)
    )


def inbox(*projects: int) -> Decision:
    outcome = Outcome.UNSURE if projects else Outcome.UNATTRIBUTED
    found = tuple(Candidate(p, 0.5 - i / 10, ()) for i, p in enumerate(projects))
    return Decision(outcome, "t", 0, candidates=found)


NO_LABEL = object()


def j(name: str, decision: Decision, truth: Any = NO_LABEL, **kw: Any) -> Judged:
    labelled = truth is not NO_LABEL
    return Judged(
        name,
        decision,
        kw.pop("group", name),
        labelled=labelled,
        project_id=truth if labelled else None,
        **kw,
    )


def test_headline_numbers() -> None:
    m = compute(
        [
            j("right", auto(1), 1),
            j("wrong", auto(1), 2),
            j("has none", auto(1), None),  # assigned, but belongs to no project: wrong
            j("unchecked", auto(1)),  # counts for the rates only
            j("offered", inbox(3, 2, 1), 1),
            j("fourth", inbox(5, 4, 3, 1), 1),
            j("nothing", inbox(), 1),
            j("inbox, none", inbox(1), None),  # no right project to offer
            j("ignored", Decision(Outcome.EXCLUDED, "t", 0), 1),
        ],
        active_days=2,
    )
    assert (m.precision.hits, m.precision.total) == (1, 3)
    assert (m.auto_rate.hits, m.auto_rate.total) == (4, 8)
    assert (m.inbox_rate.hits, m.inbox_rate.total) == (4, 8)
    assert (m.inbox_recall.hits, m.inbox_recall.total) == (1, 3)
    assert m.inbox_per_day == 2.0
    assert [w.file for w in m.wrong] == ["wrong", "has none"]


def test_a_batch_is_one_judgement() -> None:
    batch = [j(f"z{i}", auto(1), 1, group="zip") for i in range(34)]
    m = compute([*batch, j("a", auto(1), 2)], active_days=1)
    assert m.precision.value == pytest.approx(0.5)  # not 34 of 35
    assert m.precision.total == pytest.approx(2) and m.precision.files == 35
    halves = [j("x", auto(1), 1, group="g"), j("y", auto(2), 1, group="g")]
    assert compute(halves, 1).precision.value == pytest.approx(0.5)
    inbox_batch = [j(f"z{i}", inbox(), group="zip") for i in range(34)]
    assert compute(inbox_batch, 1).inbox_per_day == 34  # the work is still 34 files


def test_files_inside_project_folders_stay_out_of_the_headline() -> None:
    m = compute([j("in", auto(1), 1, in_project_path=True), j("out", auto(1), 2)], 1)
    assert m.precision.value == 0.0 and m.in_project_precision.value == 1.0
    assert m.auto_rate.files == 1


def test_bands_and_breakdowns() -> None:
    assert [band(x) for x in (0.3, 0.6, 0.6999, 0.9, 1.0)] == [
        "0.00-0.60", "0.60-0.70", "0.60-0.70", "0.90-1.00", "0.90-1.00",
    ]  # fmt: skip
    m = compute(
        [
            j("a", auto(1, 0.65), 1, file_type="pdf", origins=("zone_identifier",)),
            j("b", auto(2, 0.95, Family.ORIGIN), 1, file_type="pdf"),
        ],
        1,
    )
    assert m.calibration["0.60-0.70"].value == 1.0 and m.calibration["0.90-1.00"].value == 0.0
    assert m.by["file_type"]["pdf"].value == 0.5
    assert {k: r.value for k, r in m.by["project"].items()} == {"1": 1.0, "2": 0.0}
    assert {k: r.value for k, r in m.by["family"].items()} == {"direct": 1.0, "origin": 0.0}
    assert {k: r.value for k, r in m.by["origin"].items()} == {"zone_identifier": 1.0, "none": 0.0}


@pytest.mark.parametrize(
    ("right", "wrong", "proven"),
    [(180, 20, True), (170, 30, False), (190, 5, False), (0, 0, False)],
)
def test_target_needs_enough_evidence(right: int, wrong: int, proven: bool) -> None:
    """170 of 200 is 85 %, but its lower bound is 79 %; 190 of 195 is too few files."""
    decisions = [j(f"r{i}", auto(1), 1) for i in range(right)]
    decisions += [j(f"w{i}", auto(1), 2) for i in range(wrong)]
    assert compute(decisions, 1).precision_proven is proven


# ------------------------------------------------------------------ on a database

DL = "C:\\Users\\x\\Downloads"
DAY = 86_400_000
T = 1_796_000_000_000


class PickFirst:
    version = "first 1/x"

    def decide(self, inputs: AttributionInputs) -> Decision:
        p = inputs.projects[0].id
        e = Evidence(p, Family.DIRECT, 0.7, "secret-reason", window_title="secret-title")
        return Decision(
            Outcome.AUTO,
            self.version,
            inputs.as_of,
            project_id=p,
            candidates=(Candidate(p, 0.7, (e,)),),
        )


@pytest.fixture
def s(engine: Engine) -> Iterator[Session]:
    with Session(engine) as session:
        registry.add(session, ProjectChange(name="Alpha"), 1)
        registry.add(session, ProjectChange(name="Beta"), 1)
        for day in (0, 0, 2, 9):  # the last one is after every arrival
            session.add(ContextLogRow(ts=T + day * DAY, event=ContextEvent.FOREGROUND))
        yield session


def arrive(s: Session, name: str, ts: int) -> str:
    facts = files_repo.FileFacts(path=f"{DL}\\{name}", ts=ts)
    fid = files_repo.record_present(s, facts, FileEventType.CREATED, FileEventSource.WATCHER)
    return s.get_one(FileRow, fid).public_id


def test_evaluate_and_save(s: Session, tmp_path: Path) -> None:
    alpha, beta = (registry.find(s, n).public_id for n in ("alpha", "beta"))
    a, b = arrive(s, "secret-a.pdf", T), arrive(s, "secret-b.pdf", T + 2 * DAY)
    arrive(s, "unlabelled.pdf", T + 1)
    zipped = [arrive(s, f"zip\\{i}.jpg", T + 5) for i in range(3)]
    skipped = arrive(s, "skip\\old.txt", T + 9)
    labels = {a: Label(alpha, 1), b: Label(beta, 1), skipped: Label(None, 1)}
    labels |= {f: Label(alpha, 1, group=zipped[0]) for f in zipped}

    run = evaluate(
        s, PickFirst(), labels, idle_threshold_ms=1, skip_folders=[f"{DL}\\skip"], watched=[DL]
    )
    assert run.metrics.active_days == 2
    assert run.metrics.precision.hits == pytest.approx(2)  # a + the zip
    assert run.metrics.precision.total == pytest.approx(4)  # + b + skipped, still judged
    assert run.metrics.auto_rate.total == pytest.approx(5)

    text = format_report(run)
    assert "6 labelled (4 separate answers)" in text and "not proven" in text
    assert "should be: Beta" in text and "secret-b.pdf" in text and "secret-title" in text

    data = run_to_json(run, labels, T)
    path = save_run(tmp_path, data)
    stored = path.read_text("utf-8")
    assert "secret" not in stored and "Alpha" not in stored and "Downloads" not in stored
    loaded = json.loads(stored)
    assert loaded["decisions"][b] == {
        "outcome": "auto", "project": alpha, "score": 0.7, "margin": 0.7, "correct": False,
    }  # fmt: skip
    assert list(loaded["metrics"]["by"]["project"]) == [alpha]
    assert loaded["settings"]["auto_min_score"] == 0.6
    with pytest.raises(FileExistsError):
        save_run(tmp_path, data)
    assert run_to_json(run, {a: Label(beta, 1)}, T)["labels_digest"] != data["labels_digest"]


def test_nothing_recorded_or_labelled(s: Session) -> None:
    run = evaluate(s, InboxEngine(), {}, idle_threshold_ms=1)
    assert "no data" in format_report(run)
    json.dumps(run_to_json(run, {}, T))
    arrive(s, "a", T)
    run = evaluate(s, InboxEngine(), {}, idle_threshold_ms=1)
    assert run.metrics.inbox_rate.value == 1.0 and run.metrics.precision.value is None


def test_label_for_an_unknown_project_is_an_error(s: Session) -> None:
    with pytest.raises(ReplayError, match="not in this database"):
        evaluate(s, InboxEngine(), {arrive(s, "a", T): Label("gone", 1)}, idle_threshold_ms=1)
