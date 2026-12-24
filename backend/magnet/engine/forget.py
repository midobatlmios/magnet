"""Delete what Magnet recorded (spec §10; roadmap M5.7, D49).

- **The activity:** the context log, the sessions and the project focus, the window in
  the record of a screenshot and in the search, and the titles in decisions. Files,
  where they came from, decisions with their reasons, and answers stay, so projects keep
  their files.
- **Everything:** also the files with all that hangs on them, and what was learned.

What the user typed in stays in both cases: projects, exclusions and settings.

Deleted bytes are overwritten with zeros (``secure_delete``); the caller empties the
write-ahead log afterwards. Small steps, so live records never wait long. If it stops
halfway, doing it again finishes it.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from sqlalchemy import Delete, Update, delete, literal_column, select, update
from sqlalchemy.orm import Session

from magnet.core.logging import get_logger
from magnet.database.models import (
    ActivitySessionRow,
    AttributionRow,
    Base,
    ContextLogRow,
    FileEventRow,
    FileOriginRow,
    FileRow,
    FileSearchRow,
    OriginSource,
    ProjectFocusRow,
    ReviewRow,
    SessionProjectRow,
    SettingRow,
)
from magnet.engine.learned import FORGOTTEN_KEY
from magnet.privacy.retention import redact_batch

log = get_logger(__name__)

Step = Callable[[Session], int]

BATCH = 2_000
_ALWAYS = 1 << 62  # later than any title
_ROWID: Any = literal_column("rowid")

# Each table comes before the ones it points to.
ACTIVITY: tuple[type[Base], ...] = (
    SessionProjectRow,
    ActivitySessionRow,
    ProjectFocusRow,
    ContextLogRow,
)
FILES: tuple[type[Base], ...] = (
    ReviewRow,
    AttributionRow,
    FileSearchRow,
    FileOriginRow,
    FileEventRow,
    FileRow,
)


def forget(call: Callable[[Step], int], *, everything: bool) -> int:
    """``call`` runs one step on the single writer. Returns how many rows were deleted."""
    deleted = sum(_repeat(call, _delete_some(table)) for table in ACTIVITY)
    if everything:
        call(_run(update(AttributionRow).values(superseded_by=None)))
        deleted += sum(_repeat(call, _delete_some(table)) for table in FILES)
        call(_run(delete(SettingRow).where(SettingRow.key == FORGOTTEN_KEY)))
    else:
        # A screenshot's record is only about the window it shows.
        shots = update(FileOriginRow).where(FileOriginRow.source == OriginSource.SCREENSHOT)
        call(_run(shots.values(raw_json=None)))
        _repeat(call, lambda session: max(redact_batch(session, _ALWAYS, BATCH).counts))
        known = select(FileSearchRow.file_id).where(FileSearchRow.app.is_not(None)).limit(BATCH)
        some = update(FileSearchRow).where(FileSearchRow.file_id.in_(known.scalar_subquery()))
        _repeat(call, _run(some.values(app=None)))
    log.info("history deleted", extra={"everything": everything, "rows": deleted})
    return deleted


def _run(statement: Update | Delete) -> Step:
    return lambda session: session.connection().execute(statement).rowcount


def _delete_some(table: type[Base]) -> Step:
    if table is FileRow:
        return _delete_files
    return _delete(table)


def _delete(table: type[Base]) -> Step:
    some = select(_ROWID).select_from(table).limit(BATCH).scalar_subquery()
    return _run(delete(table).where(_ROWID.in_(some)))


def _delete_files(session: Session) -> int:
    """A record can point to another one (M6.3). The link goes in the same step, because
    recording goes on in between."""
    linked = update(FileRow).where(FileRow.moved_to_id.is_not(None))
    _run(linked.values(moved_to_id=None))(session)
    return _delete(FileRow)(session)


def _repeat(call: Callable[[Step], int], step: Step) -> int:
    total = 0
    while True:
        n = call(step)
        total += n
        if n < BATCH:
            return total
