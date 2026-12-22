"""The exclusions as the user sees and changes them (spec §8.6, §10)."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from magnet.core.errors import MagnetError
from magnet.database.models import ContextLogRow, ExcludedPatternRow, ExclusionKind
from magnet.database.repositories import engine_state

CHANGED_KEY = "exclusions_changed_ms"

# Private by nature. They are proposed when they were seen on this PC, never excluded
# without asking: for some people mail is where the project happens.
MAIL_AND_CHAT = {
    "outlook.exe": "Outlook",
    "olk.exe": "Outlook",
    "hxoutlook.exe": "Mail",
    "thunderbird.exe": "Thunderbird",
    "whatsapp.exe": "WhatsApp",
    "whatsapp.root.exe": "WhatsApp",
    "telegram.exe": "Telegram",
    "signal.exe": "Signal",
    "discord.exe": "Discord",
    "slack.exe": "Slack",
    "ms-teams.exe": "Teams",
    "teams.exe": "Teams",
    "skype.exe": "Skype",
    "messenger.exe": "Messenger",
}


@dataclass(frozen=True, slots=True)
class Rule:
    id: int
    kind: ExclusionKind
    pattern: str
    enabled: bool
    standard: bool


def rules(session: Session) -> list[Rule]:
    rows = session.scalars(select(ExcludedPatternRow).order_by(ExcludedPatternRow.id))
    return [Rule(r.id, r.kind, r.pattern, r.enabled, r.is_default) for r in rows]


def _checked(kind: ExclusionKind, text: str) -> str:
    pattern = text.strip()
    if not pattern:
        raise MagnetError("what should be left out?")
    if kind is ExclusionKind.PROCESS:
        name = PureWindowsPath(pattern.strip('"')).name
        return name if name.casefold().endswith(".exe") else f"{name}.exe"
    if kind is ExclusionKind.TITLE_REGEX:
        try:
            found = re.compile(pattern, re.IGNORECASE)
        except re.error as exc:
            raise MagnetError(f"this is not a valid pattern: {exc}") from exc
        if found.search(""):
            raise MagnetError("this pattern fits every window; nothing would be recorded")
        return pattern
    if kind is ExclusionKind.EXTENSION:
        ending = "." + pattern.lstrip("*").removeprefix(".").casefold()
        if not re.fullmatch(r'\.[^\s.\\/:*?"<>|]+', ending):
            raise MagnetError("a file type looks like .pdf")
        return ending
    # A mistyped folder would silently go on being recorded.
    path = Path(pattern.strip('"'))
    if not (path.is_absolute() and path.is_dir()):
        raise MagnetError(f"no such folder: {path}")
    return os.path.abspath(path)  # noqa: PTH100 - keep links as typed


def changed_at(session: Session) -> int:
    """What was recorded before this time followed other rules."""
    return int(engine_state.get(session, CHANGED_KEY) or 0)


def _changed(session: Session, now_ms: int) -> None:
    engine_state.put(session, CHANGED_KEY, str(now_ms))


def add(session: Session, kind: str, text: str, now_ms: int) -> str:
    """Returns the rule as it was understood."""
    try:
        known = ExclusionKind(kind)
    except ValueError:
        raise MagnetError("what kind of exclusion?") from None
    pattern = _checked(known, text)
    _changed(session, now_ms)
    rows = session.scalars(select(ExcludedPatternRow).where(ExcludedPatternRow.kind == known))
    for row in rows:
        if row.pattern.casefold() == pattern.casefold():
            row.enabled = True
            return pattern
    session.add(ExcludedPatternRow(kind=known, pattern=pattern))
    return pattern


def _row(session: Session, rule: int) -> ExcludedPatternRow:
    row = session.get(ExcludedPatternRow, rule)
    if row is None:
        raise MagnetError("this exclusion does not exist any more")
    return row


def turn(session: Session, rule: int, on: bool, now_ms: int) -> str:
    row = _row(session, rule)
    row.enabled = on
    _changed(session, now_ms)
    return row.pattern


def remove(session: Session, rule: int, now_ms: int) -> str:
    row = _row(session, rule)
    if row.is_default:
        raise MagnetError("a standard exclusion can be turned off, not removed")
    session.delete(row)
    _changed(session, now_ms)
    return row.pattern


def seen_apps(session: Session, limit: int = 40) -> list[str]:
    """The apps in the record that are not excluded, the most used first."""
    name = func.lower(ContextLogRow.process_name)
    rows = session.scalars(
        select(name)
        .where(ContextLogRow.process_name.is_not(None), ContextLogRow.excluded.is_(False))
        .group_by(name)
        .order_by(func.count().desc())
        .limit(limit)
    )
    left_out = {
        r.pattern.casefold()
        for r in rules(session)
        if r.enabled and r.kind is ExclusionKind.PROCESS
    }
    return [app for app in rows if app and app not in left_out]
