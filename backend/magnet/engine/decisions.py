"""``Decision`` ↔ ``attributions`` row (D34).

The repository (``database/repositories/attributions.py``) knows only plain values, so
that ``database`` does not depend on ``attribution``; this module joins the two.
"""

from __future__ import annotations

import json

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from magnet.attribution import AttributionSettings, Decision
from magnet.attribution.explanations import from_json, has_titles, to_json
from magnet.core.clock import Clock
from magnet.database.models import AttributionOutcome, AttributionRow, FileEventRow, FileRow
from magnet.database.repositories import attributions
from magnet.database.repositories.attributions import NewAttribution
from magnet.engine.inputs import build_inputs, load_projects
from magnet.engine.learned import load_facts


def to_row(file_id: int, decision: Decision, decided_at: int) -> NewAttribution:
    text = to_json(decision)
    checks = decision.checks
    return NewAttribution(
        file_id=file_id,
        outcome=AttributionOutcome(decision.outcome.value),
        project_id=decision.project_id,
        score=decision.score,
        margin=min(1.0, max(0.0, decision.margin)),
        candidates_json=text,
        checks_json=None
        if checks is None
        else json.dumps(
            {
                "strength": checks.strength,
                "margin": checks.margin,
                "not_ambient_only": checks.not_ambient_only,
                "no_contradiction": checks.no_contradiction,
                "about_the_file": checks.about_the_file,
            },
            separators=(",", ":"),
        ),
        engine_version=decision.engine_version,
        context_as_of=decision.context_as_of,
        learned_as_of=decision.learned_as_of,
        decided_at=decided_at,
        has_titles=has_titles(text),
    )


def store(session: Session, file_id: int, decision: Decision, decided_at: int) -> int:
    """Add ``decision`` as the file's current one (append-only); returns the row id."""
    return attributions.add(session, to_row(file_id, decision, decided_at))


def load(row: AttributionRow) -> Decision:
    return from_json(row.candidates_json)


class LiveAttribution:
    """Decides a file the moment it is first recorded (spec §5.3 steps 6-8; D37).

    Called by the pipeline inside the transaction that records the file, so the file,
    its event, its origins and its decision are written together. Only a file's first
    record is decided: not later changes of it, not the quiet first-run baseline (D17),
    and never a second time (``reattribute`` does that). Files found by a rescan or at
    startup are decided too; without live context they go to the inbox unless their
    origin decides. The view is the one replay uses (no extra delay), so replaying the
    file gives the same decision.
    """

    def __init__(
        self, idle_threshold_ms: int, clock: Clock, settings: AttributionSettings | None = None
    ) -> None:
        from magnet.attribution.decision import MagnetEngine

        self.settings = settings or AttributionSettings()  # may be replaced at any time
        self._engine = MagnetEngine()
        self._idle_ms = idle_threshold_ms
        self._clock = clock
        self.decided = 0

    def __call__(self, session: Session, file_id: int) -> int | None:
        file = session.get(FileRow, file_id)
        if file is None or file.baseline or attributions.current(session, file_id) is not None:
            return None
        events = session.scalar(
            select(func.count()).select_from(FileEventRow).where(FileEventRow.file_id == file_id)
        )
        if events != 1:
            return None  # an older file changed: it was recorded before decisions existed
        built = build_inputs(
            session,
            file,
            load_projects(session),
            idle_threshold_ms=self._idle_ms,
            settings=self.settings,
            reviews=load_facts(session),
        )
        row = store(session, file_id, self._engine.decide(built.inputs), self._clock.now_ms())
        self.decided += 1
        return row
