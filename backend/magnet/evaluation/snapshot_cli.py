"""``magnet eval snapshot | list | delete`` (M2.4b)."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import TextIO

from magnet.core.clock import Clock, SystemClock, ms_to_datetime
from magnet.core.config import Settings
from magnet.evaluation import snapshots
from magnet.privacy.retention import DAY_MS


def add_parser(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    ev = commands.add_parser("eval", help="frozen copies of your recordings for testing accuracy")
    actions = ev.add_subparsers(dest="eval_command", metavar="ACTION", required=True)
    actions.add_parser(
        "snapshot", help="copy the database; the copy keeps window titles until you delete it"
    )
    actions.add_parser("list", help="show the snapshots")
    rm = actions.add_parser("delete", help="delete a snapshot for good")
    which = rm.add_mutually_exclusive_group(required=True)
    which.add_argument("name", nargs="?", help="name from 'eval list'")
    which.add_argument("--all", action="store_true", help="delete every snapshot")


def _day(ms: int | None) -> str:
    return "-" if ms is None else ms_to_datetime(ms).astimezone().strftime("%d %b %Y")


def _show(s: snapshots.Snapshot, out: TextIO) -> None:
    c = snapshots.contents(s)
    print(
        f"{s.name}  {s.path.stat().st_size / 1e6:.1f} MB, {c.files} files, "
        f"{_day(c.first_ts)} to {_day(c.last_ts)}, {c.titles} window titles"
        + (f" ({c.cleared} already cleared)" if c.cleared else ""),
        file=out,
    )


def run(
    args: argparse.Namespace,
    settings: Settings,
    out: TextIO,
    folder: Path | None = None,
    clock: Clock | None = None,
) -> int:
    folder = folder or snapshots.FOLDER
    if args.eval_command == "snapshot":
        made = snapshots.create(settings.db_path, folder, (clock or SystemClock()).now_ms())
        print("Snapshot made:", file=out)
        _show(made, out)
        print(f"Folder: {folder}", file=out)
        print("It keeps window titles until you delete it: magnet eval delete NAME", file=out)
        due = made.created_at + settings.title_retention_days * DAY_MS
        print(f"Make the next one before {_day(due)}, so no title is lost in between.", file=out)
    elif args.eval_command == "list":
        found = snapshots.snapshots(folder)
        for s in found:
            _show(s, out)
        if not found:
            print("No snapshots. Make one: magnet eval snapshot", file=out)
    else:
        found = snapshots.snapshots(folder) if args.all else [snapshots.find(folder, args.name)]
        for s in found:
            snapshots.delete(s)
            print(f"Deleted {s.name}", file=out)
        left = len(snapshots.snapshots(folder))
        if left:
            print(
                f"{left} snapshot(s) left; they can hold the same window titles. "
                "To delete them too: magnet eval delete --all",
                file=out,
            )
        elif not found:
            print("No snapshots.", file=out)
    return 0
