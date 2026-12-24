"""GATE M1 checks (roadmap M1.25), shared by ``scripts/gate_report.py`` and the
viewer. All read-only: a ``mode=ro`` SQLite connection, no lock, counts only.
"""

from __future__ import annotations

import itertools
import json
import sqlite3
import subprocess
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from magnet.collectors.known_folders import resolve_watched_folders, watch_roots
from magnet.collectors.rescan import SnapshotKnownFiles, differences
from magnet.core.config import Settings
from magnet.database.engine import read_only_url
from magnet.database.repositories import files as files_repo
from magnet.database.repositories.exclusions import load_exclusion_set
from magnet.engine.engine import FOOTPRINT_FILE, FOOTPRINT_S
from magnet.engine.session_log import PowerEvent, ended_by_windows, read_power_events
from magnet.launch import START_FAILED, STARTUP_LOG, read_startup_log
from magnet.privacy import rules
from magnet.privacy.redaction import PrivacyFilter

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


def runs(
    con: sqlite3.Connection,
    lines: list[dict[str, Any]] | None = None,
    power: list[PowerEvent] | None = None,
) -> dict[str, int]:
    """Starts and how each run ended: clean stop, ended by Windows, or a crash."""
    # A run's rows are found by id, not time: a new run can back-date its first
    # idle_start to before its own start, which is no sign of life of the old run.
    marks = con.execute(
        "SELECT id, ts, event FROM context_log WHERE event IN ('engine_start', 'engine_stop') "
        "ORDER BY id"
    ).fetchall()
    shutdowns = crashes = 0
    for (first_id, start, a), (next_id, next_start, b) in itertools.pairwise(marks):
        if not a == b == "engine_start":
            continue
        (last_row,) = con.execute(
            "SELECT MAX(ts) FROM context_log WHERE id >= ? AND id < ?", (first_id, next_id)
        ).fetchone()
        alive = [r["ts"] for r in lines or [] if start <= r["ts"] < next_start]
        if ended_by_windows(max([last_row or start, *alive]), next_start, power or []):
            shutdowns += 1
        else:
            crashes += 1
    events = [m[2] for m in marks]
    return {
        "starts": events.count("engine_start"),
        "clean_stops": events.count("engine_stop"),
        "windows_shutdowns": shutdowns,
        "crashes": crashes,
    }


def failed_starts(data_dir: Path) -> int:
    """Background starts that failed and were retried (``magnet/launch.py``)."""
    lines = read_startup_log(data_dir / "logs" / STARTUP_LOG)
    return sum(line.get("msg") == START_FAILED for line in lines)


def missed(settings: Settings, db_url: str) -> dict[str, int]:
    from magnet.collectors.win32 import Win32FolderApi

    folders = resolve_watched_folders(
        Win32FolderApi(), settings.watched_known_folders, settings.extra_watched_folders
    )
    exclusions_db = create_engine(db_url)
    counts = {"created": 0, "deleted": 0, "modified": 0}
    try:
        with Session(exclusions_db) as s:
            privacy = PrivacyFilter(load_exclusion_set(s))
            for f in watch_roots(folders):
                root = str(f.path)
                known = SnapshotKnownFiles(files_repo.present_under(s, root))
                for obs in differences(root, known, 0, root, privacy=privacy):
                    counts[obs.kind.value] = counts.get(obs.kind.value, 0) + 1
    finally:
        exclusions_db.dispose()
    return counts


def exclusion_leaks(con: sqlite3.Connection, db_url: str) -> int:
    """Windows that the exclusions in force should have kept out."""
    eng = create_engine(db_url)
    try:
        with Session(eng) as s:
            excl = load_exclusion_set(s)
            since = rules.changed_at(s)
    finally:
        eng.dispose()
    rows = con.execute(
        "SELECT process_name, exe_path, window_title FROM context_log WHERE excluded = 0 "
        "AND process_name IS NOT NULL AND ts > ?",
        (since,),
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


def ro_urls(settings: Settings) -> tuple[str, str]:
    """(sqlite3 URI, SQLAlchemy URL) opening magnet.db read-only."""
    uri = f"{settings.db_path.as_uri()}?mode=ro"
    return uri, read_only_url(settings.db_path)


def full_report(settings: Settings, *, scan_disk: bool = True) -> dict[str, Any]:
    uri, db_url = ro_urls(settings)
    lines = read_footprint(settings.data_dir)
    con = sqlite3.connect(uri, uri=True)
    try:
        return {
            "runs": runs(con, lines, read_power_events())
            | {"failed_starts": failed_starts(settings.data_dir)},
            "footprint": footprint(lines),
            "missed_vs_rescan": missed(settings, db_url) if scan_disk else None,
            "exclusion_leaks": exclusion_leaks(con, db_url),
            "downloads": downloads(con),
            "last_access": last_access_updates(),
        }
    finally:
        con.close()
