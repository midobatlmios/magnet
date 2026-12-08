"""Show what Magnet knew when each file arrived (roadmap M2.3).

Read-only; safe while the engine is recording. Prints file names and window titles, so
it is for your own screen. The first engine to run on this data comes with M2.6.

Usage::

    python scripts/replay.py               # every file that can be labelled, one line each
    python scripts/replay.py --labelled    # only files you have labelled
    python scripts/replay.py --find TEXT   # everything about files with TEXT in their name

Add ``--snapshot latest`` to read a frozen copy instead of the live database.
"""

from __future__ import annotations

import argparse
import io
import sys
from pathlib import Path, PureWindowsPath

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from magnet.core.clock import ms_to_datetime  # noqa: E402
from magnet.core.config import load_settings  # noqa: E402
from magnet.core.errors import MagnetError  # noqa: E402
from magnet.engine.gate import ro_urls  # noqa: E402
from magnet.evaluation import snapshots  # noqa: E402
from magnet.evaluation.evaluate import labels_for  # noqa: E402
from magnet.evaluation.label_cli import clean  # noqa: E402
from magnet.evaluation.labels import LabelStore, eligible  # noqa: E402
from magnet.evaluation.replay import Case, cases  # noqa: E402


def when(ms: int) -> str:
    return ms_to_datetime(ms).astimezone().strftime("%d %b %H:%M:%S")


def detail(case: Case) -> None:
    i = case.inputs
    print(f"\n{clean(i.file.path)}")
    print(f"  arrived {when(i.file.arrived_at)}" + ("" if i.file.live else " (noticed later)"))
    for o in i.file.origins:
        print(f"  origin  {o.source.value}: {clean(o.host_url or '-')}")
        if o.window is not None:
            print(f"          window: {clean(o.window.window_title or '-')}")
    for a in i.file_activity:
        print(f"  file    {when(a.ts)}  {clean(a.path)}")
    for w in i.windows:
        text = "(private app)" if w.excluded else f"{w.process_name or ''} {w.window_title or ''}"
        print(f"  context {when(w.ts)}  {w.event.value:12} {clean(text.strip(), 80)}")


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--labelled", action="store_true")
    ap.add_argument("--find", metavar="TEXT")
    ap.add_argument(
        "--snapshot", metavar="NAME", help="use a frozen copy (see: magnet eval list), or: latest"
    )
    args = ap.parse_args()
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(errors="replace")

    settings = load_settings()
    snapshot = None
    try:
        if args.snapshot:
            snapshot = snapshots.find(snapshots.FOLDER, args.snapshot)
            snapshots.prepare(snapshot)
        elif not settings.db_path.exists():
            print("no database yet: the engine has not run")
            return 1
    except MagnetError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    db = create_engine(snapshot.url if snapshot else ro_urls(settings)[1])
    try:
        store = LabelStore(BACKEND / "evaluation" / "labels")
        with Session(db) as session:
            labels = store.labels
            if snapshot:
                labels = labels_for(session, labels, snapshot.created_at)
            files = (
                sorted(labels)
                if args.labelled
                else [i.public_id for i in eligible(session, store.skip_folders())]
            )
            found = list(cases(session, files, idle_threshold_ms=settings.idle_threshold_s * 1000))
    except MagnetError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        db.dispose()

    if args.find:
        for case in found:
            if args.find.casefold() in PureWindowsPath(case.inputs.file.path).name.casefold():
                detail(case)
        return 0
    print(f"{'arrived':16} {'live':5} {'origins':>7} {'context':>7} {'files':>6}  name")
    for case in found:
        i = case.inputs
        print(
            f"{when(i.file.arrived_at):16} {'yes' if i.file.live else 'no':5} "
            f"{len(i.file.origins):7} {len(i.windows):7} {len(i.file_activity):6}  "
            + clean(PureWindowsPath(i.file.path).name, 60)
        )
    live = sum(c.inputs.file.live for c in found)
    redacted = sum(c.redacted_titles > 0 for c in found)
    print(f"\n{len(found)} files, {live} seen live, {redacted} with titles cleared by retention")
    return 0


if __name__ == "__main__":
    sys.exit(main())
