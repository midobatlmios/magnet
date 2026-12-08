"""No engine change may make Magnet less accurate unnoticed (spec §11.3 "Guard", M2.7).

The last accepted result on the invented files is kept in git next to them. A test
compares the current engine with it, so CI fails when it got worse. Accepting a new
result is a separate step (``scripts/evaluate.py --fixtures --accept``) and shows up as
a change in git.
"""

from __future__ import annotations

import hashlib
import json
import tomllib
from dataclasses import asdict, dataclass
from pathlib import Path

from magnet.attribution import AttributionEngine
from magnet.core.errors import MagnetError
from magnet.evaluation import fixtures

CASES = "attribution.toml"
ACCEPTED = "accepted.json"
HOW = "If this is intended: python scripts/evaluate.py --fixtures --accept"


@dataclass(frozen=True, slots=True)
class Score:
    engine: str
    cases_digest: str  # results on another set of cases cannot be compared
    correct: int
    assigned: int  # outside project folders, like the headline precision (D1a)
    # Precision alone would be perfect for an engine that assigns almost nothing.
    ambiguous_assigned: int
    clear_missed: int

    @property
    def precision(self) -> float:
        return self.correct / self.assigned if self.assigned else 1.0


def measure(engine: AttributionEngine, folder: Path) -> Score:
    path = folder / CASES
    result = fixtures.run(engine, fixtures.load(path))
    data = json.dumps(tomllib.loads(path.read_text(encoding="utf-8")), sort_keys=True)
    return Score(
        engine=engine.version,
        cases_digest=hashlib.sha256(data.encode()).hexdigest()[:16],  # comments do not count
        correct=round(result.metrics.precision.hits),
        assigned=result.metrics.precision.files,
        ambiguous_assigned=len(result.not_inbox),
        clear_missed=len(result.not_auto),
    )


def problems(new: Score, accepted: Score) -> list[str]:
    """Why ``new`` may not pass; empty = fine."""
    if new.cases_digest != accepted.cases_digest:
        return ["the invented files changed, so the accepted result no longer applies"]
    found = []
    if new.precision < accepted.precision:
        found.append(f"precision fell from {accepted.precision:.1%} to {new.precision:.1%}")
    for text, now, before in (
        ("ambiguous files assigned", new.ambiguous_assigned, accepted.ambiguous_assigned),
        ("clear files missed", new.clear_missed, accepted.clear_missed),
    ):
        if now > before:
            found.append(f"{text}: {now}, was {before}")
    if not found and new != accepted and new.engine == accepted.engine:
        found.append(f"results changed, but the engine is still called {new.engine}")
    return found


def read_accepted(folder: Path) -> Score:
    path = folder / ACCEPTED
    try:
        return Score(**json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError) as exc:
        raise MagnetError(f"cannot read the accepted result in {path}: {exc}") from exc


def accept(score: Score, folder: Path) -> None:
    text = json.dumps(asdict(score), indent=2) + "\n"
    (folder / ACCEPTED).write_text(text, encoding="utf-8", newline="\n")
