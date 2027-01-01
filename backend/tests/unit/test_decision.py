"""M3.9: the decision rule and the M3 engine; D64: the screen alone never decides."""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from magnet.attribution import (
    ArrivingFile,
    AttributionInputs,
    AttributionSettings,
    Candidate,
    Evidence,
    Family,
    Focus,
    Outcome,
    Project,
)
from magnet.attribution.decision import MagnetEngine, checks, outcome
from magnet.attribution.scoring import candidates as rank
from magnet.core.observations import ContextEvent, WindowObservation

DEFAULT = AttributionSettings()


def ev(pid: int, family: Family, strength: float) -> Evidence:
    return Evidence(pid, family, strength, "test")


def ranked(*items: Evidence) -> tuple[Candidate, ...]:
    grouped: dict[int, list[Evidence]] = {}
    for e in items:
        grouped.setdefault(e.project_id, []).append(e)
    return rank(grouped, DEFAULT)


def test_no_candidates_is_unattributed() -> None:
    assert outcome((), DEFAULT)[0] is Outcome.UNATTRIBUTED


def test_clear_winner_is_assigned() -> None:
    found = ranked(
        ev(1, Family.DIRECT, 0.85), ev(1, Family.LEARNED, 0.3), ev(2, Family.SESSION, 0.2)
    )
    result, c = outcome(found, DEFAULT)
    assert result is Outcome.AUTO
    assert c.passed


@pytest.mark.parametrize("more", [(), (Family.SESSION,)])
def test_what_was_on_the_screen_never_decides_alone(more: tuple[Family, ...]) -> None:
    """Ten of ten such decisions were wrong on real files (2027-01-01)."""
    screen = (ev(1, Family.DIRECT, 0.85), *(ev(1, f, 0.4) for f in more))
    result, c = outcome(ranked(*screen), DEFAULT)
    assert result is Outcome.UNSURE  # the inbox shows it as the guess
    assert (c.strength, c.margin, c.about_the_file) == (True, True, False)
    for family in (Family.ORIGIN, Family.LEARNED, Family.FOCUS):
        assert outcome(ranked(*screen, ev(1, family, 0.3)), DEFAULT)[0] is Outcome.AUTO
    # It has to point to the same project, and to count at all.
    assert not checks(ranked(*screen, ev(2, Family.LEARNED, 0.3)), DEFAULT).about_the_file
    off = AttributionSettings(weight_learned=0.0)
    found = rank({1: [*screen, ev(1, Family.LEARNED, 0.8)]}, off)
    assert outcome(found, off)[0] is Outcome.UNSURE


def test_too_weak_is_unsure_then_unattributed() -> None:
    weak = ranked(ev(1, Family.DIRECT, 0.5))
    assert outcome(weak, DEFAULT) == (Outcome.UNSURE, checks(weak, DEFAULT))
    assert not checks(weak, DEFAULT).strength
    assert outcome(ranked(ev(1, Family.FOCUS, 0.2)), DEFAULT)[0] is Outcome.UNATTRIBUTED


def test_boundaries_are_inclusive() -> None:
    exact = ranked(ev(1, Family.LEARNED, 0.6))
    assert outcome(exact, DEFAULT)[0] is Outcome.AUTO
    assert outcome(ranked(ev(1, Family.FOCUS, 0.25)), DEFAULT)[0] is Outcome.UNSURE
    margin = ranked(ev(1, Family.DIRECT, 0.8), ev(2, Family.DIRECT, 0.6))
    assert checks(margin, DEFAULT).margin


def test_too_close_to_the_runner_up() -> None:
    close = ranked(ev(1, Family.DIRECT, 0.85), ev(2, Family.DIRECT, 0.75))
    result, c = outcome(close, DEFAULT)
    assert (result, c.strength, c.margin) == (Outcome.UNSURE, True, False)


def test_ambient_only_with_another_active_project_goes_to_the_inbox() -> None:
    c = checks(ranked(ev(1, Family.SESSION, 0.6), ev(2, Family.SESSION, 0.05)), DEFAULT)
    assert not c.not_ambient_only
    # Alone in the window, recent activity may decide (if strong enough).
    assert checks(ranked(ev(1, Family.SESSION, 0.6)), DEFAULT).not_ambient_only
    # With other support it is not ambient-only.
    mixed = ranked(
        ev(1, Family.SESSION, 0.6), ev(1, Family.FOCUS, 0.5), ev(2, Family.SESSION, 0.05)
    )
    assert checks(mixed, DEFAULT).not_ambient_only


def test_a_decisive_origin_elsewhere_blocks() -> None:
    # Inside project 2's folder: with full weight 1.0 always wins, and is no contradiction.
    c = ranked(ev(1, Family.DIRECT, 0.85), ev(1, Family.LEARNED, 0.8), ev(2, Family.ORIGIN, 1.0))
    assert c[0].project_id == 2
    assert checks(c, DEFAULT).no_contradiction
    # Two projects both decisive: the runner-up's 1.0 contradicts.
    both = ranked(ev(1, Family.ORIGIN, 1.0), ev(2, Family.ORIGIN, 1.0))
    assert not checks(both, DEFAULT).no_contradiction
    assert outcome(both, DEFAULT)[0] is Outcome.UNSURE


def test_a_decisive_origin_elsewhere_blocks_even_under_lower_weight() -> None:
    light = AttributionSettings(weight_origin=0.3)
    c = rank({1: [ev(1, Family.DIRECT, 0.85)], 2: [ev(2, Family.ORIGIN, 1.0)]}, light)
    assert c[0].project_id == 1
    assert not checks(c, light).no_contradiction
    assert outcome(c, light)[0] is Outcome.UNSURE


@given(st.lists(st.tuples(st.integers(1, 4), st.sampled_from(list(Family)), st.floats(0, 1))))
def test_auto_only_when_every_check_passes(raw: list[tuple[int, Family, float]]) -> None:
    c = ranked(*(ev(p, f, s) for p, f, s in raw))
    result, found = outcome(c, DEFAULT)
    assert (result is Outcome.AUTO) == found.passed
    if result is not Outcome.AUTO:
        best = c[0].score if c else 0.0
        assert (result is Outcome.UNSURE) == (best >= DEFAULT.unsure_min_score)


# ------------------------------------------------------------------ engine

ATLAS = Project(1, "Atlas", (r"C:\Users\sam\Desktop\atlas-web",))
OTHER = Project(2, "Other", (r"C:\Users\sam\Desktop\other",))
T = 1_000_000_000


def test_engine_end_to_end() -> None:
    engine = MagnetEngine()
    inside = AttributionInputs(
        ArrivingFile(r"C:\Users\sam\Desktop\atlas-web\a.txt", T), (ATLAS, OTHER)
    )
    d = engine.decide(inside)
    assert (d.outcome, d.project_id, d.engine_version) == (Outcome.AUTO, 1, engine.version)
    assert d.checks is not None and d.checks.passed

    code = WindowObservation(
        T - 5_000,
        ContextEvent.FOREGROUND,
        "Code.exe",
        window_title="x - atlas-web - Visual Studio Code",
    )
    b = ArrivingFile(r"C:\Users\sam\Downloads\b.pdf", T)
    d = engine.decide(AttributionInputs(b, (ATLAS, OTHER), windows=(code,)))
    assert (d.outcome, d.project_id, d.candidates[0].project_id) == (Outcome.UNSURE, None, 1)
    focused = AttributionInputs(b, (ATLAS, OTHER), windows=(code,), focus=Focus(1, T - 60_000))
    d = engine.decide(focused)
    assert (d.outcome, d.project_id) == (Outcome.AUTO, 1)
    assert engine.decide(focused) == d  # same inputs, same decision

    nothing = AttributionInputs(ArrivingFile(r"C:\Users\sam\Downloads\c.pdf", T), (ATLAS, OTHER))
    assert engine.decide(nothing).outcome is Outcome.UNATTRIBUTED


def test_decisive_origin_needs_no_margin() -> None:
    # Inside Atlas's folder while another project's IDE was in front (D33).
    c = ranked(ev(1, Family.ORIGIN, 1.0), ev(2, Family.DIRECT, 0.85))
    found = checks(c, DEFAULT)
    assert found.margin and found.passed
    assert outcome(c, DEFAULT)[0] is Outcome.AUTO
