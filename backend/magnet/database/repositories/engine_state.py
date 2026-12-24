"""Engine bookkeeping in ``engine_state`` (spec §9): when the engine last ran.

The engine writes a heartbeat regularly (M1.21) and a clean-stop time when it
shuts down. "Last ran" is the later of the two, so a crash (no clean stop) still
leaves a usable time: at most one heartbeat interval old.

Work that takes many transactions is noted before it begins, so that a start after a crash
can finish it (M6.7): the first look at a folder, and deleting the history.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence

from sqlalchemy.orm import Session

from magnet.database.models import EngineStateRow

LAST_HEARTBEAT = "last_heartbeat_ms"
LAST_CLEAN_STOP = "last_clean_stop_ms"
WATCHED = "watched_folders"
LAST_FULL_CHECK = "last_full_check_ms"
FIRST_LOOK = "first_look"
FORGETTING = "forgetting"
FORGET_COPIES = "forget_copies"


def get(session: Session, key: str) -> str | None:
    row = session.get(EngineStateRow, key)
    return row.value if row is not None else None


def put(session: Session, key: str, value: str) -> None:
    row = session.get(EngineStateRow, key)
    if row is None:
        session.add(EngineStateRow(key=key, value=value))
    else:
        row.value = value


def drop(session: Session, key: str) -> None:
    row = session.get(EngineStateRow, key)
    if row is not None:
        session.delete(row)


def _int(session: Session, key: str) -> int | None:
    raw = get(session, key)
    try:
        return int(raw) if raw is not None else None
    except ValueError:
        return None  # corrupt value: treat as unknown rather than fail at startup


def record_heartbeat(session: Session, now_ms: int) -> None:
    put(session, LAST_HEARTBEAT, str(now_ms))


def record_clean_stop(session: Session, now_ms: int) -> None:
    put(session, LAST_CLEAN_STOP, str(now_ms))


def record_full_check(session: Session, now_ms: int) -> None:
    put(session, LAST_FULL_CHECK, str(now_ms))


def last_full_check_ms(session: Session) -> int | None:
    """When SQLite last found nothing wrong in the whole file (M6.5)."""
    return _int(session, LAST_FULL_CHECK)


def record_watched(session: Session, folders: Sequence[str]) -> None:
    put(session, WATCHED, json.dumps(list(folders), ensure_ascii=False))


def watched(session: Session) -> list[str] | None:
    """The folders watched last time; None if that was never noted (before M5.7)."""
    raw = get(session, WATCHED)
    try:
        return None if raw is None else [str(f) for f in json.loads(raw)]
    except (ValueError, TypeError):
        return None


def record_first_look(session: Session, since: Mapping[str, int]) -> None:
    """Folders whose old files are not all stored yet, and when Magnet began with each."""
    if since:
        put(session, FIRST_LOOK, json.dumps(dict(since), ensure_ascii=False))
    else:
        drop(session, FIRST_LOOK)


def first_look(session: Session) -> dict[str, int]:
    try:
        return {str(f): int(ts) for f, ts in json.loads(get(session, FIRST_LOOK) or "{}").items()}
    except (ValueError, TypeError, AttributeError):
        return {}


def record_forgetting(session: Session, *, everything: bool, now_ms: int) -> None:
    """The user deletes the history from now on. The files that are there are then as on the
    first day."""
    put(session, FORGETTING, "everything" if everything else "activity")
    if everything:
        record_first_look(session, dict.fromkeys(watched(session) or (), now_ms))


def record_forgotten(session: Session) -> None:
    """The database is done. What is left are its copies."""
    drop(session, FORGETTING)
    put(session, FORGET_COPIES, "1")


def last_run_ms(session: Session) -> int | None:
    """When the engine was last known to be running; None if it never ran."""
    times = [t for t in (_int(session, LAST_HEARTBEAT), _int(session, LAST_CLEAN_STOP)) if t]
    return max(times) if times else None


def stopped_cleanly(session: Session) -> bool:
    """True if the last run ended with a clean stop (not a crash or power loss)."""
    stop, beat = _int(session, LAST_CLEAN_STOP), _int(session, LAST_HEARTBEAT)
    return stop is not None and (beat is None or stop >= beat)
