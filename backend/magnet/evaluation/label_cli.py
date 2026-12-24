"""The questions behind ``scripts/label.py`` (roadmap M2.2)."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from collections import Counter
from collections.abc import Callable, Sequence
from pathlib import Path, PureWindowsPath
from typing import TextIO

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from magnet.core.clock import Clock, SystemClock, ms_to_datetime
from magnet.core.config import load_settings
from magnet.core.errors import MagnetError
from magnet.core.terminal import clean
from magnet.database.models import ProjectRow
from magnet.engine.gate import ro_urls
from magnet.engine.inputs import attribution_settings
from magnet.evaluation.doubts import doubtful
from magnet.evaluation.labels import (
    Hints,
    Item,
    Label,
    LabelStore,
    eligible,
    group,
    hints,
    with_answers,
)
from magnet.projects import folders
from magnet.projects.merge import merged

GATE_M2 = 50
KEYS = "n = no project   s = skip for now   u = undo   f = show in folder   q = quit"


DOUBTFUL = """
You said "no project" for these files, but Magnet saw signs of one. It may well be wrong,
so it does not say which. Answer what is true: n if it is still "no project". A file you
have answered here is not asked again; you can stop with q and go on later."""


def show_in_folder(path: str) -> None:
    """Select the file in Explorer. Never opens it: it may be a program."""
    if Path(path).exists():
        subprocess.Popen(f'explorer /select,"{path}"')  # noqa: S603


class Labeller:
    def __init__(
        self,
        session: Session,
        store: LabelStore,
        clock: Clock,
        *,
        ask: Callable[[str], str] = input,
        out: TextIO | None = None,
        show: Callable[[str], None] = show_in_folder,
    ) -> None:
        self._session = session
        self._store = store
        self._clock = clock
        self._ask = ask
        self._out = out or sys.stdout
        self._show = show
        self.projects = sorted(
            session.scalars(select(ProjectRow).where(ProjectRow.archived.is_(False))),
            key=lambda p: p.name.casefold(),
        )

    def _print(self, text: str = "") -> None:
        print(text, file=self._out)

    def run(self, groups: Sequence[list[Item]]) -> None:
        queue = list(groups)
        i = 0
        done: list[tuple[int, dict[str, Label | None]]] = []  # for undo
        while queue:
            at_end = i == len(queue)
            items = [] if at_end else queue[i]
            if at_end:
                self._print()
                self._print("That was the last one. Enter = finish   u = undo")
            else:
                self._describe(items, f"{i + 1}/{len(queue)}")
            try:
                answer = self._ask("> ").strip().casefold()
            except (EOFError, KeyboardInterrupt):
                answer = "q"
            if answer == "q" or (at_end and answer != "u"):
                break
            if answer == "s":
                i += 1
            elif answer == "u":
                if done:
                    i, previous = done.pop()
                    self._store.restore(previous)
                else:
                    self._print("Nothing to undo.")
            elif answer == "f":
                self._show(items[0].current_path)
            elif answer == "e" and len(items) > 1:
                queue[i : i + 1] = [[item] for item in items]
            elif answer == "n" or (answer.isdecimal() and 1 <= int(answer) <= len(self.projects)):
                project = None if answer == "n" else self.projects[int(answer) - 1].public_id
                ids = [item.public_id for item in items]
                done.append((i, {f: self._store.labels.get(f) for f in ids}))
                self._store.set(ids, project, self._clock.now_ms())
                i += 1
            else:
                self._print("Not one of the choices.")
        self._print("\nSaved.")

    def _describe(self, items: list[Item], position: str) -> None:
        first = items[0]
        h: Hints = hints(self._session, first)
        when = ms_to_datetime(first.arrived_at).astimezone().strftime("%a %d %b %H:%M")
        self._print(f"\n[{position}] " + clean(PureWindowsPath(first.path).name))
        if len(items) > 1:
            self._print(f"  and {len(items) - 1} more that arrived with it")
        self._print(f"  arrived  {when}" + ("" if first.live else " (noticed later)"))
        self._print(f"  folder   {clean(first.folder)}")
        for name, value in (("from", h.url), ("page", h.referrer), ("window", h.window)):
            if value:
                self._print(f"  {name:8} {clean(value)}")
        old = self._store.labels.get(first.public_id)
        if old is not None:
            self._print(f"  answer   {self.name_of(old.project)}")
        self._print(
            "  " + "   ".join(f"{n} = {p.name}" for n, p in enumerate(self.projects, start=1))
        )
        self._print(f"  {KEYS}" + ("   e = one by one" if len(items) > 1 else ""))

    def name_of(self, project: str | None) -> str:
        if project is None:
            return "no project"
        row = self._session.scalars(
            select(ProjectRow).where(ProjectRow.public_id == project)
        ).first()
        if row is None:
            return "(deleted project)"
        into = merged(self._session).get(row.id, row.id)
        return self._session.get_one(ProjectRow, into).name

    def stats(self, items: Sequence[Item]) -> None:
        labels = self._store.labels
        known = with_answers(self._session, labels)
        left = sum(item.public_id not in known for item in items)
        self._print(f"\n{len(labels)} files labelled, {left} left")
        if more := len(known.keys() - labels.keys()):
            self._print(f"{more} more answered in Magnet itself (they count as labels too)")
        self._print(
            f"{self._store.judgements()} of {GATE_M2} separate answers for GATE M2 "
            "(files answered together count once)"
        )
        names = Counter(x.project for x in labels.values())
        total = Counter[str]()  # a merged project counts for the one it is part of
        for project, n in names.items():
            total[self.name_of(project)] += n
        for name, n in total.most_common():
            self._print(f"  {n:4}  {name}")


def watched_folders() -> list[str]:
    return folders.watched(load_settings())


def main(labels_dir: Path, description: str, argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=description, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--stats", action="store_true", help="only show the counts")
    ap.add_argument("--redo", action="store_true", help="ask about answered files too")
    ap.add_argument(
        "--doubtful", action="store_true", help="ask again where Magnet doubts a 'no project'"
    )
    ap.add_argument("--skip-folder", action="append", default=[], metavar="FOLDER")
    args = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")  # a name the console cannot show

    settings = load_settings()
    if not settings.db_path.exists():
        print("no database yet: the engine has not run")
        return 1
    db = create_engine(ro_urls(settings)[1])
    try:
        store = LabelStore(labels_dir)
        for folder in args.skip_folder:
            store.add_skip_folder(os.path.abspath(folder))  # noqa: PTH100 - keep links as typed
        with Session(db) as session:
            items = eligible(session, store.skip_folders())
            labeller = Labeller(session, store, SystemClock())
            if not args.stats and not args.skip_folder:
                if not labeller.projects:
                    print("Register your projects first: python -m magnet project add ...")
                    return 1
                if args.doubtful:
                    print("Looking for doubtful answers ...")
                    again = doubtful(
                        session,
                        store.labels,
                        now_ms=SystemClock().now_ms(),
                        idle_threshold_ms=settings.idle_threshold_s * 1000,
                        settings=attribution_settings(settings),
                    )
                    print(DOUBTFUL if again else "There are none.")
                    todo = [i for i in items if i.public_id in again]
                else:
                    known = with_answers(session, store.labels)
                    todo = [i for i in items if args.redo or i.public_id not in known]
                labeller.run(group(todo, watched_folders()))
            labeller.stats(items)
    except MagnetError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        db.dispose()
    return 0
