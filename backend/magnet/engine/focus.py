"""The project the user picked in the tray (spec §5.6 family F, §8.7; D50).

Each choice is a row, also "no focus", so a replay finds the focus a file really arrived
under. It ends by itself:

- two hours after the choice;
- when the user has gone: no input for the idle time, the PC locked or asleep;
- when Magnet was paused or stopped: nobody knows what happened meanwhile.

These ends are not stored. They are read from the context log, by the rule of ``inputs``:
what counts is what Magnet knew at that moment, and it notices idleness only after the
idle time has passed.
"""

from __future__ import annotations

from sqlalchemy import func, inspect, select
from sqlalchemy.orm import Session

from magnet.attribution import Focus
from magnet.core.errors import MagnetError
from magnet.core.observations import ContextEvent
from magnet.database.models import ContextLogRow, ProjectFocusRow, ProjectRow
from magnet.projects.merge import merged

FOCUS_MS = 2 * 60 * 60_000
# An idle period is dated at the last input, and that can be the click on the choice itself.
_CLICK_MS = 10_000
# Not ``suspend``: it is known only when the PC wakes up.
_ENDS = (
    ContextEvent.LOCK,
    ContextEvent.RESUME,
    ContextEvent.PAUSED,
    ContextEvent.ENGINE_START,
    ContextEvent.ENGINE_STOP,
)


def choose(session: Session, project_id: int | None, now_ms: int) -> None:
    """Pick a project, or none."""
    if project_id is not None:
        project = session.get(ProjectRow, project_id)
        if project is None or project.archived:
            raise MagnetError("this project does not exist any more")
    session.add(ProjectFocusRow(set_at=now_ms, project_id=project_id))


def focus_at(session: Session, ts: int, idle_threshold_ms: int) -> Focus | None:
    """The focus a file arriving at ``ts`` gets."""
    if not inspect(session.connection()).has_table(ProjectFocusRow.__tablename__):
        return None  # a database (or snapshot) from before M5.8
    choice = session.scalars(
        select(ProjectFocusRow)
        .where(ProjectFocusRow.set_at <= ts)
        .order_by(ProjectFocusRow.set_at.desc(), ProjectFocusRow.id.desc())
        .limit(1)
    ).first()
    if choice is None or choice.project_id is None or ts >= choice.set_at + FOCUS_MS:
        return None
    if _gone(session, choice.set_at, ts, idle_threshold_ms):
        return None
    project = merged(session).get(choice.project_id, choice.project_id)
    return Focus(project, choice.set_at)


def _gone(session: Session, since: int, ts: int, idle_threshold_ms: int) -> bool:
    log = ContextLogRow
    ended = select(log.id).where(log.event.in_(_ENDS), log.ts > since, log.ts <= ts).limit(1)
    if session.scalars(ended).first() is not None:
        return True
    idle = session.scalar(
        select(func.min(log.id)).where(
            log.event == ContextEvent.IDLE_START,
            log.ts >= since - _CLICK_MS,
            log.ts <= ts - idle_threshold_ms,
        )
    )
    if idle is None:
        return False
    # The first record made after ``ts``: what was written behind it came later still.
    later = session.scalar(select(func.min(log.id)).where(log.ts > ts))
    return later is None or idle < later
