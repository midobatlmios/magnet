"""``magnet project history``: what happened in a project (spec §6, M4.6)."""

from __future__ import annotations

import argparse
from datetime import date, timedelta
from itertools import groupby
from typing import TextIO

from magnet.core.clock import Clock, SystemClock, ms_to_datetime
from magnet.core.config import Settings
from magnet.core.terminal import clean
from magnet.projects import registry
from magnet.search.cli import NO_DATABASE, plain_output, reader
from magnet.search.dates import Period
from magnet.search.history import Entry, History, history

DAYS = 7


def add_parser(actions: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = actions.add_parser("history", help="what happened in a project")
    p.add_argument("project", help="name or number from 'project list'")
    p.add_argument(
        "--days", type=_days, default=DAYS, metavar="N", help=f"today included, normally {DAYS}"
    )


def _days(text: str) -> int:
    if not text.isdecimal() or not 1 <= int(text) <= 3650:
        raise argparse.ArgumentTypeError("a number from 1 to 3650")
    return int(text)


def run(
    args: argparse.Namespace, settings: Settings, out: TextIO, clock: Clock | None = None
) -> int:
    if not settings.db_path.exists():
        print(NO_DATABASE, file=out)
        return 0
    now = (clock or SystemClock()).now_ms()
    today = _day(now)
    since, _ = Period(today - timedelta(days=args.days - 1), today).bounds_ms()
    with reader(settings) as session:
        project = registry.find(session, args.project)
        found = history(session, project.id, since, now + 1)
    plain_output(out)
    _print(found, args.days, out)
    return 0


def _day(ms: int) -> date:
    return ms_to_datetime(ms).astimezone().date()


def _time(ms: int) -> str:
    return ms_to_datetime(ms).astimezone().strftime("%H:%M")


def _when(entry: Entry) -> str:
    start, end = _time(entry.start), _time(entry.end)
    # A session is told by its start: this is a history, not a time sheet (spec §6).
    return start if start == end or entry.session_id is not None else f"{start}-{end}"


def _print(found: History, days: int, out: TextIO) -> None:
    print(clean(found.project), file=out)
    if found.last_activity is None:
        print("Nothing is known about it yet.", file=out)
        return
    last = ms_to_datetime(found.last_activity).astimezone()
    print(f"Last activity: {last:%a %d %b %Y %H:%M}", file=out)
    if not found.entries:
        period = "today" if days == 1 else f"in the last {days} days"
        print(f"\nNothing {period}. To look further back: --days N", file=out)
    # The newest day first, and each day in the order it happened.
    by_day = [(day, list(e)) for day, e in groupby(found.entries, key=lambda e: _day(e.start))]
    for day, entries in reversed(by_day):
        print(f"\n{day:%a %d %b %Y}", file=out)
        for entry in entries:
            print(f"  {_when(entry):<11}  {clean(str(entry), 160)}", file=out)
