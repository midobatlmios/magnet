"""Read the enabled exclusion rules from ``excluded_patterns``."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from magnet.database.models import ExcludedPatternRow
from magnet.privacy.exclusions import ExclusionRule, ExclusionSet


def load_rules(session: Session) -> list[ExclusionRule]:
    rows = session.scalars(
        select(ExcludedPatternRow)
        .where(ExcludedPatternRow.enabled.is_(True))
        .order_by(ExcludedPatternRow.id)
    )
    return [ExclusionRule(kind=str(r.kind), pattern=r.pattern) for r in rows]


def load_exclusion_set(session: Session) -> ExclusionSet:
    return ExclusionSet.from_rules(load_rules(session))
