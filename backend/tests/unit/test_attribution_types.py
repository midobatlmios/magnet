"""M2.1: inputs cannot show the future; decisions cannot contradict themselves."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from magnet.attribution import (
    ArrivingFile,
    AttributionEngine,
    AttributionInputs,
    AttributionSettings,
    Candidate,
    Checks,
    Decision,
    Evidence,
    Family,
    FileActivity,
    Focus,
    LearnedAssociation,
    LearnedKind,
    Origin,
    Outcome,
    Project,
)
from magnet.core.observations import ContextEvent, OriginSource, WindowObservation

T = 1_000_000
FILE = ArrivingFile(path=r"C:\Users\x\Downloads\a.pdf", arrived_at=T)
PROJECTS = (Project(1, "One"), Project(2, "Two"))


def win(ts: int) -> WindowObservation:
    return WindowObservation(ts=ts, event=ContextEvent.FOREGROUND)


def ev(project: int = 1, strength: float = 0.7, family: Family = Family.DIRECT) -> Evidence:
    return Evidence(project, family, strength, "because")


def inputs(**kw: Any) -> AttributionInputs:
    return AttributionInputs(file=FILE, projects=PROJECTS, **kw)


def test_context_ends_at_arrival_by_default() -> None:
    got = inputs(windows=(win(T - 5), win(T)), file_activity=(FileActivity(T - 9, "x"),))
    assert got.context_as_of == got.as_of == T
    assert got == inputs(windows=got.windows, file_activity=got.file_activity, context_as_of=T)


def test_context_up_to_30_s_after_arrival_must_be_asked_for() -> None:
    assert inputs(windows=(win(T + 30_000),), context_as_of=T + 30_000).as_of == T + 30_000


LEARNED = (LearnedAssociation(LearnedKind.DOMAIN, "x.org", 1, agree=1),)


@pytest.mark.parametrize(
    ("kw", "message"),
    [
        ({"windows": (win(T + 1),)}, "newer than context_as_of"),
        ({"file_activity": (FileActivity(T + 1, "x"),)}, "newer than context_as_of"),
        ({"windows": (win(5), win(4))}, "oldest first"),
        ({"context_as_of": T + 30_001}, "context_as_of"),
        ({"context_as_of": T - 1}, "context_as_of"),
        ({"learned": LEARNED}, "need learned_as_of"),
        ({"learned": LEARNED, "learned_as_of": T + 1}, "newer than the arrival"),
        # reviews stay bound to the arrival even when the context window is longer
        ({"learned_as_of": T + 1, "context_as_of": T + 9}, "newer than the arrival"),
        ({"focus": Focus(1, since=T + 1)}, "focus"),
    ],
)
def test_inputs_refuse_the_future(kw: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        inputs(**kw)


def test_screenshot_window_from_the_future_refused() -> None:
    shot = Origin(OriginSource.SCREENSHOT, window=win(T + 1))
    with pytest.raises(ValueError, match="origin's window"):
        AttributionInputs(file=replace(FILE, origins=(shot,)), projects=PROJECTS)


def test_duplicate_project_refused() -> None:
    with pytest.raises(ValueError, match="twice"):
        AttributionInputs(file=FILE, projects=(PROJECTS[0], PROJECTS[0]))


@pytest.mark.parametrize(
    "kw",
    [
        {"auto_min_score": 1.1},
        {"weight_session": -0.1},
        {"weight_focus": float("nan")},
        {"unsure_min_score": 0.7},
        {"session_half_life_ms": 0},
    ],
)
def test_settings_refuse_nonsense(kw: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        AttributionSettings(**kw)


def test_every_family_has_a_weight() -> None:
    assert {AttributionSettings().weight(f) for f in Family} == {1.0}


def test_strongest_item_per_family() -> None:
    weak, strong, tie = ev(strength=0.6), ev(strength=0.8), ev(strength=0.8)
    origin = ev(strength=0.5, family=Family.ORIGIN)
    best = Candidate(1, 0.9, (weak, strong, tie, origin)).strongest()
    assert best[Family.DIRECT] is strong and best[Family.ORIGIN] is origin and len(best) == 2


C1, C2 = Candidate(1, 0.8, (ev(1),)), Candidate(2, 0.3, (ev(2),))
OK = Checks(True, True, True, True)
AUTO = Decision(Outcome.AUTO, "test-1", T, project_id=1, candidates=(C1, C2), checks=OK)


def test_score_and_margin() -> None:
    assert AUTO.score == 0.8 and AUTO.margin == pytest.approx(0.5)
    assert replace(AUTO, candidates=(C1,)).margin == 0.8
    nothing = Decision(Outcome.UNATTRIBUTED, "test-1", T)
    assert nothing.score == nothing.margin == 0.0


@pytest.mark.parametrize(
    "kw",
    [
        {"project_id": 2},
        {"project_id": None},
        {"candidates": (C2, C1)},
        {"candidates": (C1, C1)},
        {"candidates": ()},
        {"checks": replace(OK, margin=False)},
        {"outcome": Outcome.UNSURE},
    ],
)
def test_contradictory_decisions_refused(kw: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        replace(AUTO, **kw)


def test_evidence_must_match_its_candidate_and_range() -> None:
    with pytest.raises(ValueError, match="another project"):
        Candidate(1, 0.5, (ev(2),))
    with pytest.raises(ValueError, match="strength"):
        ev(strength=1.2)


def test_any_object_with_version_and_decide_is_an_engine() -> None:
    class Never:
        version = "never-1"

        def decide(self, inputs: AttributionInputs) -> Decision:
            return Decision(Outcome.UNATTRIBUTED, self.version, inputs.as_of)

    engine: AttributionEngine = Never()
    assert engine.decide(inputs()) == engine.decide(inputs())
