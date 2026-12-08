"""M2.7: the build fails when the current engine gets worse on the invented files."""

from __future__ import annotations

import shutil
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from magnet.attribution import AttributionInputs, Decision
from magnet.attribution.baseline import BaselineEngine
from magnet.core.errors import MagnetError
from magnet.evaluation.evaluate import ENGINES, InboxEngine
from magnet.evaluation.guard import (
    CASES,
    HOW,
    Score,
    accept,
    measure,
    problems,
    read_accepted,
)

FOLDER = Path(__file__).resolve().parents[1] / "fixtures"


def test_current_engine_is_not_worse_than_accepted() -> None:
    """The guard itself. The current engine is the last one in ENGINES."""
    engine = list(ENGINES.values())[-1]()
    found = problems(measure(engine, FOLDER), read_accepted(FOLDER))
    assert not found, f"{engine.version}: {'; '.join(found)}. {HOW}"


OLD = Score("e-1", "cases", 8, 10, ambiguous_assigned=2, clear_missed=3)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({}, None),
        ({"engine": "e-2"}, None),
        ({"engine": "e-2", "correct": 9}, None),
        ({"engine": "e-2", "correct": 7}, "precision fell from 80.0% to 70.0%"),
        ({"engine": "e-2", "correct": 80, "assigned": 101}, "precision fell"),
        ({"engine": "e-2", "correct": 9, "ambiguous_assigned": 3}, "ambiguous files assigned: 3"),
        ({"engine": "e-2", "correct": 2, "assigned": 2, "clear_missed": 9}, "missed: 9, was 3"),
        ({"correct": 9}, "still called e-1"),
        ({"engine": "e-2", "cases_digest": "other", "correct": 10}, "invented files changed"),
    ],
)
def test_problems(change: dict[str, Any], message: str | None) -> None:
    found = problems(replace(OLD, **change), OLD)
    assert found == [] if message is None else message in "; ".join(found)


class Careless(BaselineEngine):
    """The baseline, but it forgets that rescan finds have no window at arrival."""

    version = "careless-1"

    def decide(self, inputs: AttributionInputs) -> Decision:
        live = replace(inputs, file=replace(inputs.file, live=True))
        return replace(super().decide(live), engine_version=self.version)


def test_worse_engines_are_caught() -> None:
    baseline = measure(BaselineEngine(), FOLDER)
    careless = problems(measure(Careless(), FOLDER), baseline)
    assert any("precision fell" in p for p in careless)
    assert any("ambiguous" in p for p in careless)
    (lazy,) = problems(measure(InboxEngine(), FOLDER), baseline)
    assert "clear files missed" in lazy


def test_accept(tmp_path: Path) -> None:
    with pytest.raises(MagnetError, match="cannot read the accepted result"):
        read_accepted(tmp_path)
    shutil.copy(FOLDER / CASES, tmp_path)
    score = measure(BaselineEngine(), tmp_path)
    accept(score, tmp_path)
    assert read_accepted(tmp_path) == score

    cases = tmp_path / CASES
    text = cases.read_text(encoding="utf-8")
    cases.write_text(text + "\n# a comment\n", encoding="utf-8")
    assert measure(BaselineEngine(), tmp_path) == score
    cases.write_text(text.replace("ago = 400", "ago = 401"), encoding="utf-8")
    assert problems(measure(BaselineEngine(), tmp_path), score)
