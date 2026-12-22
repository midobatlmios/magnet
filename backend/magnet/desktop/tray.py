"""What the tray shows and what its menu does (spec §5.6 "Manual focus", §8.7; D50).

How it looks is in ``icon.py``.
"""

from __future__ import annotations

from collections.abc import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from magnet.api.services import Services
from magnet.core.clock import ms_to_datetime
from magnet.database.models import ProjectRow
from magnet.desktop.icon import Choice, Look, TrayState
from magnet.engine.focus import FOCUS_MS, choose, focus_at
from magnet.engine.status_report import build_report
from magnet.privacy.pause import PauseStatus
from magnet.projects.merge import merged

# The checks count rows in the database. A pause and the focus are looked up every time.
CHECK_MS = 30_000


class Tray:
    def __init__(
        self, services: Services, open_page: Callable[[], None], leave: Callable[[], None]
    ) -> None:
        self._services = services
        self.open_page = open_page
        self.leave = leave
        self._broken: list[str] = []
        self._checked_at: int | None = None

    # ------------------------------------------------------------ what it shows

    def state(self, *, fresh: bool = False) -> TrayState:
        """``fresh``: for the menu, with all projects. Else what the icon needs, cheaply."""
        s = self._services
        now = s.clock.now_ms()
        broken = self._check(now, fresh)
        pause = s.pause.status()
        with s.read() as session:
            picked = focus_at(session, now, s.settings.idle_threshold_s * 1000)
            projects = _projects(session) if fresh or picked else []
        focus = next((p for p in projects if picked and p.id == picked.project_id), None)

        lines = [f"Not working: {_listed(broken)}"] if broken else []
        if pause.paused:
            lines.append(_paused(pause, now))
        elif not broken:
            lines.append("Recording")
        if broken:
            look = Look.PROBLEM
        elif pause.paused:
            look = Look.PAUSED
        else:
            look = Look.FOCUS if focus else Look.RECORDING
        return TrayState(
            look=look,
            lines=tuple(lines),
            paused=pause.paused,
            projects=tuple(projects),
            focus=focus,
            focus_until=_until(picked.since + FOCUS_MS, now) if picked else "",
        )

    def _check(self, now: int, fresh: bool) -> list[str]:
        """The same checks as the first page and ``magnet status``."""
        if fresh or self._checked_at is None or abs(now - self._checked_at) >= CHECK_MS:
            report = build_report(self._services.settings, self._services.clock)
            self._broken = [c.name for c in report.checks if c.level == "error"]
            self._checked_at = now
        return self._broken

    # ------------------------------------------------------------ what it does

    def pause(self, minutes: int | None) -> None:
        self._services.pause.pause(None if minutes is None else minutes * 60_000)

    def resume(self) -> None:
        self._services.pause.resume()

    def focus(self, project_id: int | None) -> None:
        now = self._services.clock.now_ms()
        self._services.write(lambda session: choose(session, project_id, now))


def _projects(session: Session) -> list[Choice]:
    gone = merged(session)
    rows = session.execute(
        select(ProjectRow.id, ProjectRow.name).where(ProjectRow.archived.is_(False))
    )
    found = [Choice(id_, name) for id_, name in rows if id_ not in gone]
    return sorted(found, key=lambda p: p.name.casefold())


def _listed(names: list[str]) -> str:
    more = f" and {len(names) - 2} more" if len(names) > 2 else ""
    return ", ".join(names[:2]) + more


def _paused(pause: PauseStatus, now: int) -> str:
    if pause.corrupt:
        return "Paused (its file cannot be read)"
    return "Paused" if pause.until is None else f"Paused {_until(pause.until, now)}"


def _until(ms: int, now: int) -> str:
    end, today = (ms_to_datetime(t).astimezone() for t in (ms, now))
    if end.date() == today.date():
        return f"until {end:%H:%M}"
    return f"until {end:%A %H:%M}" if (end - today).days < 6 else f"until {end.day} {end:%b}"
