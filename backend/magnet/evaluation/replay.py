"""Run an engine over recorded files, each as of its arrival (spec §11.3, M2.3)."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from magnet.attribution import (
    AttributionEngine,
    AttributionInputs,
    AttributionSettings,
    Decision,
)
from magnet.core.errors import MagnetError
from magnet.database.models import FileRow
from magnet.engine.inputs import build_inputs, load_projects
from magnet.engine.learned import load_facts


class ReplayError(MagnetError):
    """The replay cannot be trusted."""


@dataclass(frozen=True, slots=True)
class Case:
    file: str  # public_id, as in the labels
    inputs: AttributionInputs
    redacted_titles: int


@dataclass(frozen=True, slots=True)
class Result:
    case: Case
    decision: Decision


def cases(
    session: Session,
    files: Iterable[str],
    *,
    idle_threshold_ms: int,
    settings: AttributionSettings | None = None,
    context_delay_ms: int = 0,
) -> Iterator[Case]:
    """Inputs for each file (public IDs), in the order given."""
    projects = load_projects(session)
    reviews = load_facts(session)
    for public_id in files:
        row = session.scalars(select(FileRow).where(FileRow.public_id == public_id)).first()
        if row is None:
            # dropping it silently would change every percentage
            raise ReplayError(f"file {public_id} is not in this database")
        built = build_inputs(
            session,
            row,
            projects,
            idle_threshold_ms=idle_threshold_ms,
            settings=settings,
            context_delay_ms=context_delay_ms,
            reviews=reviews,
        )
        yield Case(public_id, built.inputs, built.redacted_titles)


def replay(engine: AttributionEngine, recorded: Iterable[Case]) -> Iterator[Result]:
    for case in recorded:
        decision = engine.decide(case.inputs)
        if engine.decide(case.inputs) != decision:
            raise ReplayError(f"{engine.version} gives two answers for file {case.file}")
        if decision.engine_version != engine.version:
            raise ReplayError(f"{engine.version} signed a decision as {decision.engine_version}")
        if decision.context_as_of != case.inputs.as_of:
            raise ReplayError(f"{engine.version} reports another context_as_of than it was given")
        known = {p.id for p in case.inputs.projects}
        if any(c.project_id not in known for c in decision.candidates):
            raise ReplayError(f"{engine.version} proposed an unregistered project")
        yield Result(case, decision)
