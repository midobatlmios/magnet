"""M3.8: noisy-OR scoring."""

from __future__ import annotations

from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from magnet.attribution import AttributionSettings, Evidence, Family
from magnet.attribution.scoring import candidates, score

DEFAULT = AttributionSettings()

unit = st.floats(0.0, 1.0, allow_nan=False)
families = st.sampled_from(list(Family))


def ev(family: Family, strength: float, pid: int = 1) -> Evidence:
    return Evidence(pid, family, strength, f"{family.value} {strength}")


items = st.lists(st.builds(ev, families, unit), max_size=12)
weights = st.builds(
    AttributionSettings,
    weight_origin=unit,
    weight_direct=unit,
    weight_session=unit,
    weight_learned=unit,
    weight_focus=unit,
)


# ------------------------------------------------------------------ examples


def test_no_evidence_scores_zero() -> None:
    assert score([], DEFAULT) == 0.0


def test_a_decisive_item_scores_one() -> None:
    assert score([ev(Family.ORIGIN, 1.0), ev(Family.FOCUS, 0.5)], DEFAULT) == 1.0


def test_families_join_as_a_noisy_or() -> None:
    assert score([ev(Family.DIRECT, 0.85), ev(Family.SESSION, 0.5)], DEFAULT) == pytest.approx(
        1 - 0.15 * 0.5
    )
    assert score([ev(Family.DIRECT, 0.5), ev(Family.SESSION, 0.5)], DEFAULT) == pytest.approx(0.75)


def test_only_the_strongest_item_of_a_family_counts() -> None:
    one = [ev(Family.SESSION, 0.5)]
    assert score([*one, ev(Family.SESSION, 0.4), ev(Family.SESSION, 0.5)], DEFAULT) == score(
        one, DEFAULT
    )


def test_weights_scale_each_family() -> None:
    half = AttributionSettings(weight_direct=0.5)
    assert score([ev(Family.DIRECT, 0.8)], half) == pytest.approx(0.4)
    assert score([ev(Family.DIRECT, 0.8)], AttributionSettings(weight_direct=0.0)) == 0.0


def test_a_single_weak_candidate_keeps_its_low_score() -> None:
    (c,) = candidates({7: [ev(Family.FOCUS, 0.3, 7)]}, DEFAULT)
    assert c.score == pytest.approx(0.3)


def test_candidates_best_first_ties_by_id_and_zero_scores_left_out() -> None:
    found = candidates(
        {
            3: [ev(Family.SESSION, 0.4, 3)],
            1: [ev(Family.SESSION, 0.4, 1)],
            2: [ev(Family.DIRECT, 0.8, 2), ev(Family.DIRECT, 0.3, 2)],
            4: [ev(Family.LEARNED, 0.0, 4)],
        },
        DEFAULT,
    )
    assert [(c.project_id, round(c.score, 6)) for c in found] == [(2, 0.8), (1, 0.4), (3, 0.4)]
    assert len(found[0].evidence) == 2  # weaker items stay for the explanation


# ------------------------------------------------------------------ properties


@given(items, weights)
def test_score_is_between_0_and_1(evidence: list[Evidence], settings: AttributionSettings) -> None:
    assert 0.0 <= score(evidence, settings) <= 1.0


@given(items, st.builds(ev, families, unit), weights)
def test_more_evidence_never_lowers_the_score(
    evidence: list[Evidence], extra: Evidence, settings: AttributionSettings
) -> None:
    assert score([*evidence, extra], settings) >= score(evidence, settings)


@given(items, families, unit, unit, weights)
def test_a_stronger_item_never_lowers_the_score(
    evidence: list[Evidence], family: Family, a: float, b: float, settings: AttributionSettings
) -> None:
    low, high = sorted((a, b))
    assert score([*evidence, ev(family, high)], settings) >= score(
        [*evidence, ev(family, low)], settings
    )


@given(items, families, unit, unit)
def test_a_bigger_weight_never_lowers_the_score(
    evidence: list[Evidence], family: Family, a: float, b: float
) -> None:
    low, high = sorted((a, b))
    name = f"weight_{family.value}"
    lighter: dict[str, Any] = {name: low}
    heavier: dict[str, Any] = {name: high}
    assert score(evidence, AttributionSettings(**heavier)) >= score(
        evidence, AttributionSettings(**lighter)
    )


@given(items, items, weights)
def test_no_normalization_other_projects_do_not_change_a_score(
    mine: list[Evidence], theirs: list[Evidence], settings: AttributionSettings
) -> None:
    others = [ev(e.family, e.strength, 2) for e in theirs]
    alone = {c.project_id: c.score for c in candidates({1: mine}, settings)}
    together = {c.project_id: c.score for c in candidates({1: mine, 2: others}, settings)}
    assert together.get(1) == alone.get(1)
    assert together.get(1, 0.0) == score(mine, settings)
