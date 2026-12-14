"""Stored decisions and reviews (spec §9; D34). Append-only.

- ``add`` stores a new decision for a file and links the file's current one to it
  (``superseded_by``). A reviewed decision is never superseded: what the user judged
  stays the current answer (GATE M3, "reviews never alter original decisions").
- ``review`` adds a review; a later review of the same decision is a new row.
- Nothing else changes a row, except retention clearing window titles (D2a).
- One current decision per file is kept here, not by a unique index: SQLite checks a
  unique index per statement, and the new row's id is only known once it is inserted.
  All writes go through the one writer (D6).

Projects are stored as they were decided. Read them through ``current_project`` (or
``projects.merge.merged()``) so that a merged project counts for the one it became part of.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import exists, select
from sqlalchemy.orm import Session

from magnet.core.errors import MagnetError
from magnet.database.models import (
    AttributionOutcome,
    AttributionRow,
    ReviewRow,
    ReviewVerdict,
    ReviewVia,
)


@dataclass(frozen=True, slots=True)
class NewAttribution:
    file_id: int
    outcome: AttributionOutcome
    project_id: int | None
    score: float
    margin: float
    candidates_json: str
    checks_json: str | None
    engine_version: str
    context_as_of: int
    learned_as_of: int | None
    decided_at: int
    has_titles: bool


def current(session: Session, file_id: int) -> AttributionRow | None:
    return session.scalars(
        select(AttributionRow).where(
            AttributionRow.file_id == file_id, AttributionRow.superseded_by.is_(None)
        )
    ).first()


def is_reviewed(session: Session, attribution_id: int) -> bool:
    return bool(session.scalar(select(exists().where(ReviewRow.attribution_id == attribution_id))))


def add(session: Session, new: NewAttribution) -> int:
    """Store ``new`` as the file's current decision; returns its id."""
    before = current(session, new.file_id)
    if before is not None and is_reviewed(session, before.id):
        raise MagnetError("this file's decision was reviewed: it is not replaced")
    row = AttributionRow(
        file_id=new.file_id,
        outcome=new.outcome,
        project_id=new.project_id,
        score=new.score,
        margin=new.margin,
        candidates_json=new.candidates_json,
        checks_json=new.checks_json,
        engine_version=new.engine_version,
        context_as_of=new.context_as_of,
        learned_as_of=new.learned_as_of,
        decided_at=new.decided_at,
        has_titles=new.has_titles,
    )
    session.add(row)
    session.flush()
    if before is not None:
        before.superseded_by = row.id
    session.flush()
    return row.id


def history(session: Session, file_id: int) -> list[AttributionRow]:
    """Every decision about the file, oldest first."""
    return list(
        session.scalars(
            select(AttributionRow)
            .where(AttributionRow.file_id == file_id)
            .order_by(AttributionRow.id)
        )
    )


def review(
    session: Session,
    attribution_id: int,
    verdict: ReviewVerdict,
    correct_project_id: int | None,
    via: ReviewVia,
    reviewed_at: int,
) -> int:
    row = session.get(AttributionRow, attribution_id)
    if row is None:
        raise MagnetError("no such decision")
    if verdict is ReviewVerdict.SKIPPED and correct_project_id is not None:
        raise MagnetError("a skipped review names no project")
    if verdict is ReviewVerdict.CORRECT and correct_project_id != row.project_id:
        raise MagnetError("'correct' must name the project that was decided")
    if verdict is ReviewVerdict.INCORRECT and correct_project_id == row.project_id:
        raise MagnetError("'incorrect' must name another project, or none")
    r = ReviewRow(
        attribution_id=attribution_id,
        verdict=verdict,
        correct_project_id=correct_project_id,
        reviewed_at=reviewed_at,
        via=via,
    )
    session.add(r)
    session.flush()
    return r.id


def latest_review(session: Session, attribution_id: int) -> ReviewRow | None:
    return session.scalars(
        select(ReviewRow)
        .where(ReviewRow.attribution_id == attribution_id)
        .order_by(ReviewRow.reviewed_at.desc(), ReviewRow.id.desc())
    ).first()


def current_project(project_id: int | None, merged: dict[int, int]) -> int | None:
    """The project a stored id counts for now (D29)."""
    return None if project_id is None else merged.get(project_id, project_id)
