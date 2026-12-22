"""Measure how well an engine links your recorded files (spec §11, roadmap M2.4).

Read-only toward Magnet's database; safe while the engine is recording. The report names
your files and window titles, so it is for your own screen. ``--save`` keeps the numbers
(without any name, path or title) in ``evaluation/runs/`` to compare engines later.

The right answers are your labels (``label.py``) and what you answered in Magnet itself.
``--live`` does not run an engine: it judges what Magnet really decided at the time. Its
numbers are the ones of the Accuracy page.

Usage::

    python scripts/evaluate.py [--engine NAME] [--snapshot NAME] [--save]
    python scripts/evaluate.py --live                        # the Accuracy page as text
    python scripts/evaluate.py [--engine NAME] --fixtures    # the invented files instead
    python scripts/evaluate.py --fixtures --accept           # set the bar for CI (M2.7)
"""

from __future__ import annotations

import argparse
import io
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from magnet.core.clock import SystemClock  # noqa: E402
from magnet.core.config import load_settings  # noqa: E402
from magnet.core.errors import MagnetError  # noqa: E402
from magnet.engine.gate import ro_urls  # noqa: E402
from magnet.engine.inputs import attribution_settings  # noqa: E402
from magnet.evaluation import fixtures, guard, snapshots  # noqa: E402
from magnet.evaluation.evaluate import (  # noqa: E402
    ENGINES,
    evaluate,
    format_report,
    labels_for,
    run_to_json,
    save_run,
)
from magnet.evaluation.label_cli import watched_folders  # noqa: E402
from magnet.evaluation.labels import LabelStore, with_answers  # noqa: E402
from magnet.evaluation.live import format_live, measure  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--engine", choices=sorted(ENGINES), default=list(ENGINES)[-1])
    ap.add_argument("--save", action="store_true", help="keep the numbers in evaluation/runs/")
    ap.add_argument(
        "--snapshot", metavar="NAME", help="use a frozen copy (see: magnet eval list), or: latest"
    )
    ap.add_argument("--fixtures", action="store_true", help="use the invented test files")
    ap.add_argument(
        "--accept", action="store_true", help="with --fixtures: later engines must be this good"
    )
    ap.add_argument(
        "--live", action="store_true", help="what Magnet really decided, as on the Accuracy page"
    )
    args = ap.parse_args(argv)
    if args.live and (args.snapshot or args.save or args.fixtures):
        ap.error("--live cannot be combined with --snapshot, --save or --fixtures")
    if args.accept and not args.fixtures:
        ap.error("--accept needs --fixtures")
    if args.accept and args.engine != list(ENGINES)[-1]:
        ap.error("only the current engine can be accepted")
    if args.fixtures and (args.snapshot or args.save):
        ap.error("--fixtures cannot be combined with --snapshot or --save")
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(errors="replace")

    if args.fixtures:
        engine = ENGINES[args.engine]()
        folder = BACKEND / "tests" / "fixtures"
        cases = fixtures.load(folder / guard.CASES)
        print(fixtures.format_run(engine.version, fixtures.run(engine, cases)))
        if args.accept:
            guard.accept(guard.measure(engine, folder), folder)
            print(f"\nAccepted: {folder / guard.ACCEPTED}")
        return 0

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
        if args.live:
            with Session(db) as session:
                print(format_live(measure(session, watched_folders())))
            return 0
        store = LabelStore(BACKEND / "evaluation" / "labels")
        with Session(db) as session:
            labels = store.labels
            if snapshot:
                labels = labels_for(session, labels, snapshot.created_at)
                newer = len(store.labels) - len(labels)
                print(f"Snapshot {snapshot.name} ({newer} newer labels left out)")
            labels = with_answers(session, labels)
            run = evaluate(
                session,
                ENGINES[args.engine](),
                labels,
                idle_threshold_ms=settings.idle_threshold_s * 1000,
                skip_folders=store.skip_folders(),
                watched=watched_folders(),
                settings=attribution_settings(settings),
            )
            print(format_report(run))
            if args.save:
                data = run_to_json(
                    run, labels, SystemClock().now_ms(), snapshot.name if snapshot else None
                )
                print(f"\nSaved: {save_run(BACKEND / 'evaluation' / 'runs', data)}")
    except MagnetError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        db.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(main())
