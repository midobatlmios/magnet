"""Read-only queries behind ``magnet view`` (a local viewer for the 7-day run; the
full interface is M5). Every query runs on a ``mode=ro`` connection: the viewer can
never change or lock the database the engine is writing.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import PureWindowsPath
from typing import Any

from magnet.core.config import Settings

DAY_MS = 86_400_000

# Context events that change "what was going on" (window rows set it explicitly).
_MARKER_STATE = {
    "idle_start": "idle",
    "lock": "locked",
    "suspend": "asleep",
    "paused": "recording paused",
    "engine_stop": "Magnet off",
}
_RESUME_EVENTS = {"idle_end", "unlock", "resume", "unpaused", "engine_start"}


def connect(settings: Settings) -> sqlite3.Connection:
    con = sqlite3.connect(f"{settings.db_path.as_uri()}?mode=ro", uri=True, timeout=5)
    con.row_factory = sqlite3.Row
    return con


def local_day_bounds(day: datetime) -> tuple[int, int]:
    """UTC ms of local midnight for ``day`` (a local date) and the next midnight."""
    start = day.replace(hour=0, minute=0, second=0, microsecond=0).astimezone()
    end = (start + timedelta(days=1)).astimezone()
    return int(start.timestamp() * 1000), int(end.timestamp() * 1000)


# ------------------------------------------------------------------ overview


def overview_counts(con: sqlite3.Connection, now_ms: int, day_start_ms: int) -> dict[str, int]:
    one = lambda sql, *a: con.execute(sql, a).fetchone()[0]  # noqa: E731
    return {
        "files_total": one("SELECT count(*) FROM files"),
        "files_baseline": one("SELECT count(*) FROM files WHERE baseline = 1"),
        "files_new": one("SELECT count(*) FROM files WHERE baseline = 0"),
        "files_new_today": one(
            "SELECT count(*) FROM files WHERE baseline = 0 AND first_seen_at >= ?", day_start_ms
        ),
        "events_today": one("SELECT count(*) FROM file_events WHERE ts >= ?", day_start_ms),
        "missing": one("SELECT count(*) FROM files WHERE status != 'present'"),
        "downloads_with_origin": one(
            "SELECT count(DISTINCT file_id) FROM file_origins WHERE source = 'zone_identifier'"
        ),
        "screenshots_with_context": one(
            "SELECT count(*) FROM file_origins WHERE source = 'screenshot'"
        ),
        "context_today": one("SELECT count(*) FROM context_log WHERE ts >= ?", day_start_ms),
    }


# ------------------------------------------------------------------ files


@dataclass(frozen=True)
class FileItem:
    public_id: str
    name: str
    folder: str
    file_type: str | None
    size: int | None
    status: str
    first_seen_at: int
    last_seen_at: int
    baseline: bool
    arrived_while_off: bool
    origin: str  # short "where it came from", "" if unknown


def _origin_summary(zone_host: str | None, zone_ref: str | None, shot_raw: str | None) -> str:
    if shot_raw:
        try:
            raw = json.loads(shot_raw)
        except ValueError:
            raw = {}
        app = raw.get("process_name") or "?"
        title = raw.get("window_title")
        return f"screenshot of {app}" + (f" — {title}" if title else "")
    url = zone_ref or zone_host
    return f"downloaded from {url}" if url else ""


def recent_files(
    con: sqlite3.Connection, *, include_baseline: bool = False, limit: int = 200
) -> list[FileItem]:
    rows = con.execute(
        "SELECT f.public_id, f.current_path, f.file_type, f.size, f.status, f.first_seen_at, "
        "f.last_seen_at, f.baseline, f.arrived_while_not_running, "
        "z.host_url, z.referrer_url, s.raw_json AS shot "
        "FROM files f "
        "LEFT JOIN file_origins z ON z.file_id = f.id AND z.source = 'zone_identifier' "
        "LEFT JOIN file_origins s ON s.file_id = f.id AND s.source = 'screenshot' "
        "WHERE (? OR f.baseline = 0) "
        "ORDER BY f.first_seen_at DESC, f.id DESC LIMIT ?",
        (include_baseline, limit),
    ).fetchall()
    out = []
    for r in rows:
        p = PureWindowsPath(r["current_path"])
        out.append(
            FileItem(
                public_id=r["public_id"],
                name=p.name,
                folder=str(p.parent),
                file_type=r["file_type"],
                size=r["size"],
                status=r["status"],
                first_seen_at=r["first_seen_at"],
                last_seen_at=r["last_seen_at"],
                baseline=bool(r["baseline"]),
                arrived_while_off=bool(r["arrived_while_not_running"]),
                origin=_origin_summary(r["host_url"], r["referrer_url"], r["shot"]),
            )
        )
    return out


def file_detail(con: sqlite3.Connection, public_id: str) -> dict[str, Any] | None:
    f = con.execute("SELECT * FROM files WHERE public_id = ?", (public_id,)).fetchone()
    if f is None:
        return None
    events = con.execute(
        "SELECT event_type, old_path, new_path, ts, source FROM file_events "
        "WHERE file_id = ? ORDER BY ts, id",
        (f["id"],),
    ).fetchall()
    origins = con.execute(
        "SELECT source, zone_id, host_url, referrer_url, tab_url, download_started_at, raw_json "
        "FROM file_origins WHERE file_id = ?",
        (f["id"],),
    ).fetchall()
    return {
        "file": dict(f),
        "events": [dict(e) for e in events],
        "origins": [dict(o) for o in origins],
    }


# ------------------------------------------------------------------ activity


@dataclass(frozen=True)
class Segment:
    start: int
    end: int
    kind: str  # "window", "excluded", or a marker state ("idle", "locked", ...)
    app: str | None = None
    title: str | None = None
    title_redacted: bool = False

    @property
    def seconds(self) -> int:
        return max(0, (self.end - self.start) // 1000)


def activity(con: sqlite3.Connection, start_ms: int, end_ms: int, now_ms: int) -> list[Segment]:
    """What was in front, merged into segments (consecutive equal states joined)."""
    rows = con.execute(
        "SELECT ts, event, process_name, window_title, title_redacted, excluded "
        "FROM context_log WHERE ts >= ? AND ts < ? ORDER BY ts, id",
        (start_ms, end_ms),
    ).fetchall()
    segments: list[Segment] = []
    cur: Segment | None = None

    def close(at: int) -> None:
        nonlocal cur
        if cur is not None and at > cur.start:
            segments.append(
                Segment(cur.start, at, cur.kind, cur.app, cur.title, cur.title_redacted)
            )
        cur = None

    for r in rows:
        ev, ts = r["event"], r["ts"]
        if ev in _RESUME_EVENTS:
            if cur is not None and cur.kind in _MARKER_STATE.values():
                close(ts)
            continue
        if ev in _MARKER_STATE:
            state = Segment(ts, ts, _MARKER_STATE[ev])
        elif r["excluded"]:
            state = Segment(ts, ts, "excluded")
        elif ev in ("foreground", "title_change", "poll"):
            state = Segment(
                ts, ts, "window", r["process_name"], r["window_title"], bool(r["title_redacted"])
            )
        else:
            continue
        same = cur is not None and (cur.kind, cur.app, cur.title) == (
            state.kind,
            state.app,
            state.title,
        )
        if not same:
            close(ts)
            cur = state
    if cur is not None:
        close(min(end_ms, now_ms))
    return segments


def app_totals(segments: list[Segment]) -> list[tuple[str, int]]:
    """Seconds per app (window segments only), largest first."""
    totals: dict[str, int] = {}
    for s in segments:
        if s.kind == "window":
            key = s.app or "unknown"
            totals[key] = totals.get(key, 0) + s.seconds
    return sorted(totals.items(), key=lambda kv: -kv[1])
