"""GATE M1 / M1.25 report for the 7-day real run. Read-only: opens magnet.db with
``mode=ro`` and takes no lock, so it is safe while the engine is recording.

Reports (spec M1 gate, roadmap M1.25):

1. runs        — engine starts, clean stops, crashes (a start with no stop before it);
2. footprint   — average CPU (% of one core, D18) and peak memory from the engine's
                 own ``footprint.jsonl`` (one sample every 10 min);
3. missed      — watched folders scanned now vs. present records (no file missed);
4. exclusions  — stored context rows that an exclusion should have stripped (must be 0);
5. downloads   — share of live downloads with HostUrl / ReferrerUrl (decides M1.20b);
6. access time — whether NTFS "Date accessed" updates are on (Magnet's reads change it).

Usage::

    python scripts/gate_report.py [--json]

Prints counts only: no titles, no file names.
"""

from __future__ import annotations

import argparse
import itertools
import json
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from magnet.collectors.known_folders import resolve_watched_folders, watch_roots
from magnet.collectors.rescan import diff, scan_tree
from magnet.core.config import Settings, load_settings
from magnet.database.repositories import files as files_repo
from magnet.database.repositories.exclusions import load_exclusion_set
from magnet.engine.engine import FOOTPRINT_FILE, FOOTPRINT_S

MAX_STEP_S = 2.5 * FOOTPRINT_S  # a longer gap = machine asleep or engine off: not counted


def footprint(lines: list[dict[str, Any]]) -> dict[str, Any]:
    """Average CPU % of one core over running time, peak memory, share on battery."""
    cpu = wall = battery = 0.0
    for _, group in itertools.groupby(lines, key=lambda r: r.get("pid")):
        rows = list(group)
        for a, b in itertools.pairwise(rows):
            step = (b["ts"] - a["ts"]) / 1000
            if 0 < step <= MAX_STEP_S:
                cpu += max(0.0, b["cpu_s"] - a["cpu_s"])
                wall += step
                battery += step if b.get("power") == "battery" else 0.0
    return {
        "hours_measured": round(wall / 3600, 1),
        "cpu_core_pct": round(100 * cpu / wall, 3) if wall else None,
        "peak_working_set_mb": round(max((r["working_set"] for r in lines), default=0) / 2**20, 1),
        "peak_private_mb": round(max((r["private"] for r in lines), default=0) / 2**20, 1),
        "battery_share": round(battery / wall, 2) if wall else None,
    }


def read_footprint(data_dir: Path) -> list[dict[str, Any]]:
    path = data_dir / FOOTPRINT_FILE
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue  # a line cut by a crash
    return out


def runs(con: sqlite3.Connection) -> dict[str, int]:
    events = [
        r[0]
        for r in con.execute(
            "SELECT event FROM context_log WHERE event IN ('engine_start', 'engine_stop') "
            "ORDER BY ts, id"
        )
    ]
    starts = events.count("engine_start")
    crashes = sum(1 for a, b in itertools.pairwise(events) if a == b == "engine_start")
    return {"starts": starts, "clean_stops": events.count("engine_stop"), "crashes": crashes}


def missed(settings: Settings, db_url: str) -> dict[str, int]:
    from magnet.collectors.win32 import Win32FolderApi

    folders = resolve_watched_folders(
        Win32FolderApi(), settings.watched_known_folders, settings.extra_watched_folders
    )
    exclusions_db = create_engine(db_url)
    counts = {"created": 0, "deleted": 0, "modified": 0}
    try:
        with Session(exclusions_db) as s:
            excl = load_exclusion_set(s)
            for f in watch_roots(folders):
                root = str(f.path)
                disk = {p: st for p, st in scan_tree(root).items() if not excl.path_excluded(p)}
                known = files_repo.present_under(s, root)
                for obs in diff(root, disk, known, 0, root):
                    counts[obs.kind.value] = counts.get(obs.kind.value, 0) + 1
    finally:
        exclusions_db.dispose()
    return counts


def exclusion_leaks(con: sqlite3.Connection, db_url: str) -> int:
    eng = create_engine(db_url)
    try:
        with Session(eng) as s:
            excl = load_exclusion_set(s)
    finally:
        eng.dispose()
    rows = con.execute(
        "SELECT process_name, exe_path, window_title FROM context_log WHERE excluded = 0 "
        "AND process_name IS NOT NULL"
    )
    return sum(1 for p, e, t in rows if excl.window_excluded(p, e, t))


def downloads(con: sqlite3.Connection) -> dict[str, Any]:
    from magnet.collectors.win32 import Win32FolderApi

    dl = resolve_watched_folders(Win32FolderApi(), ["downloads"])
    if not dl:
        return {}
    key = files_repo.path_key(str(dl[0].path)) + "\\"
    rows = con.execute(
        "SELECT f.id, o.host_url, o.referrer_url FROM files f "
        "JOIN file_events e ON e.file_id = f.id AND e.event_type = 'created' "
        "AND e.source = 'watcher' "
        "LEFT JOIN file_origins o ON o.file_id = f.id AND o.source = 'zone_identifier' "
        "WHERE f.baseline = 0 AND f.path_key >= ? AND f.path_key < ? GROUP BY f.id",
        (key, key + "\U0010ffff"),
    ).fetchall()
    n = len(rows)
    return {
        "live_downloads": n,
        "with_host_url": sum(1 for _, h, _ in rows if h),
        "with_referrer_url": sum(1 for _, _, r in rows if r),
        "with_neither": sum(1 for _, h, r in rows if not h and not r),
    }


def last_access_updates() -> str:
    try:
        out = subprocess.run(
            ["fsutil", "behavior", "query", "DisableLastAccess"],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        ).stdout.strip()
    except OSError:
        return "unknown"
    return out or "unknown"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    settings = load_settings()
    if not settings.db_path.exists():
        print("no database yet: the engine has not run")
        return 1
    uri = f"{settings.db_path.as_uri()}?mode=ro"
    db_url = f"sqlite+pysqlite:///file:{settings.db_path.as_posix()}?mode=ro&uri=true"
    con = sqlite3.connect(uri, uri=True)
    try:
        report: dict[str, Any] = {
            "runs": runs(con),
            "footprint": footprint(read_footprint(settings.data_dir)),
            "missed_vs_rescan": missed(settings, db_url),
            "exclusion_leaks": exclusion_leaks(con, db_url),
            "downloads": downloads(con),
            "last_access": last_access_updates(),
        }
    finally:
        con.close()
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        for k, v in report.items():
            print(f"{k:18} {v}")
        f = report["footprint"]
        cpu = f.get("cpu_core_pct")
        print(
            f"\nCPU {'PASS' if cpu is not None and cpu < 2 else 'FAIL/none'} ({cpu} % of a core) - "
            f"memory {'PASS' if f['peak_working_set_mb'] < 150 else 'FAIL'} - "
            f"exclusions {'PASS' if report['exclusion_leaks'] == 0 else 'FAIL'}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
