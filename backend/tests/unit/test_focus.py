"""M5.8: the project picked in the tray, and when it ends by itself (spec §5.6 F, D50)."""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from magnet.attribution import Focus
from magnet.core.errors import MagnetError
from magnet.core.observations import ContextEvent as E
from magnet.database.models import ContextLogRow, ProjectRow
from magnet.engine.focus import FOCUS_MS, choose, focus_at
from magnet.projects.merge import merge
from tests.demo import HOUR, MINUTE, Demo
from tests.web import NOW

IDLE = 5 * MINUTE
SECOND = 1_000


def log(s: Session, *events: tuple[E, int]) -> None:
    for event, ts in events:
        s.add(ContextLogRow(ts=NOW + ts, event=event))
        s.flush()  # in this order


@pytest.mark.parametrize(
    ("events", "after", "active"),
    [
        ([], 0, True),
        ([], -1, False),
        ([], 2 * HOUR - 1, True),
        ([], 2 * HOUR, False),
        # Idle: known to Magnet only when the idle time has passed.
        ([(E.IDLE_START, 10 * MINUTE)], 15 * MINUTE - 1, True),
        ([(E.IDLE_START, 10 * MINUTE)], 15 * MINUTE, False),
        ([(E.IDLE_START, 10 * MINUTE), (E.IDLE_END, 20 * MINUTE)], 30 * MINUTE, False),
        # The click on the choice was the last input.
        ([(E.IDLE_START, -SECOND)], 5 * MINUTE, False),
        # Idle until the user came back to pick a project.
        ([(E.IDLE_START, -6 * MINUTE), (E.IDLE_END, -SECOND)], 10 * MINUTE, True),
        ([(E.LOCK, 10 * MINUTE)], 10 * MINUTE - 1, True),
        ([(E.LOCK, 10 * MINUTE), (E.UNLOCK, 11 * MINUTE)], 12 * MINUTE, False),
        ([(E.SUSPEND, 10 * MINUTE)], 11 * MINUTE, True),
        ([(E.SUSPEND, 10 * MINUTE), (E.RESUME, 20 * MINUTE)], 20 * MINUTE, False),
        ([(E.PAUSED, 10 * MINUTE), (E.UNPAUSED, 12 * MINUTE)], 13 * MINUTE, False),
        ([(E.ENGINE_STOP, 10 * MINUTE)], 11 * MINUTE, False),
        ([(E.ENGINE_START, 10 * MINUTE)], 11 * MINUTE, False),
        ([(E.FOREGROUND, 10 * MINUTE), (E.POLL, 11 * MINUTE)], 12 * MINUTE, True),
        # Magnet noticed the idle time only after something newer: not known at 16 min.
        ([(E.POLL, 17 * MINUTE), (E.IDLE_START, 10 * MINUTE)], 16 * MINUTE, True),
        ([(E.POLL, 17 * MINUTE), (E.IDLE_START, 10 * MINUTE)], 18 * MINUTE, False),
    ],
)
def test_the_focus_ends_by_itself(
    s: Session, d: Demo, events: list[tuple[E, int]], after: int, active: bool
) -> None:
    atlas = d.project("Atlas")
    choose(s, atlas, NOW)
    log(s, *events)
    assert focus_at(s, NOW + after, IDLE) == (Focus(atlas, NOW) if active else None)


def test_the_last_choice_counts(s: Session, d: Demo) -> None:
    atlas, bank = d.project("Atlas"), d.project("Bank")
    for ago, project in ((60, atlas), (40, bank), (20, None)):
        choose(s, project, NOW - ago * MINUTE)
    found = [focus_at(s, NOW - ago * MINUTE, IDLE) for ago in (50, 30, 10)]
    assert [f and f.project_id for f in found] == [atlas, bank, None]
    choose(s, bank, NOW)  # and it can start again, for two more hours
    assert focus_at(s, NOW + FOCUS_MS - 1, IDLE) == Focus(bank, NOW)


def test_a_merged_project_becomes_the_one_it_is_part_of(s: Session, d: Demo) -> None:
    old, atlas = d.project("Atlas old"), d.project("Atlas")
    choose(s, old, NOW)
    merge(s, old, atlas, NOW + 1)
    assert focus_at(s, NOW + 2, IDLE) == Focus(atlas, NOW)


def test_only_a_project_in_use_can_be_picked(s: Session, d: Demo) -> None:
    gone = d.project("Gone")
    s.get_one(ProjectRow, gone).archived = True
    for project in (gone, 99):
        with pytest.raises(MagnetError, match="does not exist"):
            choose(s, project, NOW)
    assert focus_at(s, NOW, IDLE) is None


def test_an_older_database_has_no_focus(s: Session) -> None:
    s.execute(text("DROP TABLE project_focus"))
    assert focus_at(s, NOW, IDLE) is None
