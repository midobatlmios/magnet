"""Re-attribution (spec §5.6; D36): decide unreviewed files again, as new rows.

When the engine or its settings change, the current decision of every file that nobody
reviewed is replayed with the same view it had: what Magnet knew at the arrival, the
same context delay, and reviews made before the arrival only (D5, D22). A different
answer is stored as a new row that supersedes the old one; the old one is kept. A
reviewed decision is never replayed, and an unchanged answer adds nothing.

By default only decisions made by another engine version are replayed; ``everything``
replays them all (for a change of settings, which rows do not record).

One decision takes 30 to 50 ms, so hundreds of them in one transaction would keep every
other change waiting. ``in_steps`` saves a few at a time.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from itertools import batched
from typing import Protocol

from sqlalchemy import Select, exists, select
from sqlalchemy.orm import Session

from magnet.attribution import AttributionEngine, AttributionSettings
from magnet.core.errors import MagnetError
from magnet.core.logging import get_logger
from magnet.database.models import AttributionRow, FileRow, ReviewRow
from magnet.engine.decisions import load, store
from magnet.engine.inputs import build_inputs, load_projects
from magnet.engine.learned import load_facts

log = get_logger(__name__)

STEP = 10  # decisions in one transaction: about half a second


class Write(Protocol):
    """Runs a piece of work on the database as one transaction, and waits for it."""

    def __call__[T](self, work: Callable[[Session], T], /) -> T: ...


@dataclass
class Summary:
    considered: int = 0  # unreviewed current decisions looked at
    changed: int = 0  # stored (or, in a dry run, would be stored) as new rows
    unchanged: int = 0
    failed: int = 0  # could not be rebuilt (logged)
    moves: Counter[tuple[str, str]] = field(default_factory=Counter)  # (old, new) outcome


def _to_decide(engine: AttributionEngine, everything: bool) -> Select[AttributionRow]:
    """The current decisions that nobody reviewed, oldest first."""
    reviewed = exists().where(ReviewRow.attribution_id == AttributionRow.id)
    query = select(AttributionRow).where(AttributionRow.superseded_by.is_(None), ~reviewed)
    if not everything:
        query = query.where(AttributionRow.engine_version != engine.version)
    return query.order_by(AttributionRow.id)


def in_steps(
    write: Write,
    engine: AttributionEngine,
    *,
    idle_threshold_ms: int,
    now_ms: int,
    everything: bool = False,
    settings: AttributionSettings | None = None,
) -> int:
    """``reattribute``, a few decisions per transaction. Returns how many changed.

    A decision that was reviewed or replaced between two steps is left alone. If it stops
    halfway, what is decided stays, and running it again does the rest.
    """

    def step(ids: Collection[int]) -> Callable[[Session], int]:
        return lambda session: (
            reattribute(
                session,
                engine,
                idle_threshold_ms=idle_threshold_ms,
                now_ms=now_ms,
                everything=everything,
                settings=settings,
                only=ids,
            ).changed
        )

    query = _to_decide(engine, everything).with_only_columns(AttributionRow.id)
    ids = write(lambda session: list(session.scalars(query)))
    return sum(write(step(part)) for part in batched(ids, STEP))


def reattribute(
    session: Session,
    engine: AttributionEngine,
    *,
    idle_threshold_ms: int,
    now_ms: int,
    everything: bool = False,
    write: bool = True,
    settings: AttributionSettings | None = None,
    only: Collection[int] | None = None,
) -> Summary:
    """Decide them all again; ``only``: those of these ids that are still to be decided."""
    summary = Summary()
    settings = settings or AttributionSettings()
    projects = load_projects(session)
    reviews = load_facts(session)
    query = _to_decide(engine, everything)
    if only is not None:
        query = query.where(AttributionRow.id.in_(only))
    for row in list(session.scalars(query)):
        summary.considered += 1
        file = session.get(FileRow, row.file_id)
        delay = row.context_as_of - (file.first_seen_at if file else row.context_as_of)
        try:
            if file is None:
                raise MagnetError("the file is gone from the database")
            built = build_inputs(
                session,
                file,
                projects,
                idle_threshold_ms=idle_threshold_ms,
                settings=settings,
                context_delay_ms=max(0, min(delay, settings.direct_window_ms)),
                reviews=reviews,
            )
            new = engine.decide(built.inputs)
        except (MagnetError, ValueError) as exc:
            summary.failed += 1
            log.warning(
                "re-attribution failed", extra={"attribution_id": row.id, "reason": str(exc)}
            )
            continue
        try:
            same = load(row) == new
        except (ValueError, KeyError, TypeError):
            same = False  # an unreadable old explanation: the new one replaces it
        if same:
            summary.unchanged += 1
            continue
        summary.changed += 1
        summary.moves[(row.outcome.value, new.outcome.value)] += 1
        if write:
            store(session, row.file_id, new, now_ms)
    return summary
