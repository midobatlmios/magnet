"""``magnet status``: collector health report (spec M1 "a magnet status command
reports collector health"; dashboard §8.2 later shows the same facts).

Read-only and lock-free — it never takes ``magnet.lock`` (that could make an engine
starting at the same instant fail). Sources:

- ``status.json`` — the engine's live counters (``engine/health.py``);
- ``pause.json`` — recording paused or not;
- ``logs/startup.log`` — failed starts and crashes, from the launcher (``magnet/launch.py``);
- ``magnet.db`` opened **read-only** — heartbeat, clean stop, row counts.

Engine state:

- ``never_run``      no status file and no heartbeat;
- ``running``        snapshot fresh (< 3 status intervals) and not marked stopped;
- ``stopped``        last snapshot says it stopped;
- ``not_responding`` snapshot stale without a stop mark (crashed, killed or hung).

Output is plain ASCII (piped output on Windows uses the console code page).

Each component gets a check: ``error`` (stopped / dead), ``warn`` (errors seen but
running), ``ok``. The report is ``ok`` when there is no ``error``.
"""

from __future__ import annotations

import sqlite3
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any, Literal

from magnet.core.clock import Clock, ms_to_datetime
from magnet.core.config import Settings
from magnet.engine import health
from magnet.engine.engine import HEARTBEAT_S
from magnet.launch import CRASHED, GO_BACK, START_FAILED, STARTUP_LOG, is_damage, read_startup_log
from magnet.privacy.pause import PauseControl, PauseStatus

Level = Literal["ok", "warn", "error"]
EngineState = Literal["never_run", "running", "stopped", "not_responding"]

DAY_MS = 86_400_000
STALE_FACTOR = 3  # snapshot / heartbeat older than this many intervals = not responding
WRITER_BACKLOG_WARN = 1_000

LABELS = {
    "writer": "database writer",
    "window_collector": "window collector",
    "idle": "idle detector",
    "file_watcher": "file watcher",
    "rescanner": "rescanner",
    "stability_gate": "stability gate",
    "downloads": "download tracker",
    "pipeline": "file pipeline",
    "hashes": "file hashes",
    "text": "text in files",
    "retention": "title retention",
    "database_file": "database file",
    "backups": "database backups",
    "web": "web page",
    "tray": "tray icon",
}


@dataclass(frozen=True)
class Check:
    name: str
    level: Level
    detail: str


@dataclass
class DbFacts:
    revision: str | None = None
    last_heartbeat_ms: int | None = None
    last_clean_stop_ms: int | None = None
    files: int = 0
    files_missing: int = 0
    files_moved: int = 0  # probably, to another drive
    files_baseline: int = 0
    file_events_24h: int = 0
    last_file_event_ms: int | None = None
    context_rows_24h: int = 0
    last_context_ms: int | None = None
    titles_redacted: int = 0
    origins: dict[str, int] = field(default_factory=dict)
    error: str | None = None


@dataclass
class StatusReport:
    now_ms: int
    state: EngineState
    pid: int | None
    started_at_ms: int | None
    snapshot_at_ms: int | None
    clean_stop: bool | None
    pause: PauseStatus
    db: DbFacts | None
    checks: list[Check]

    @property
    def ok(self) -> bool:
        return all(c.level != "error" for c in self.checks)

    def to_json(self) -> dict[str, Any]:
        data = asdict(self)
        data["ok"] = self.ok
        return data


# ------------------------------------------------------------------ database


def read_db_facts(settings: Settings, now_ms: int) -> DbFacts | None:
    """Row counts and engine bookkeeping, read-only. None if there is no database."""
    path = settings.db_path
    if not path.exists():
        return None
    facts = DbFacts()
    try:
        con = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=5)
    except sqlite3.Error as exc:
        facts.error = str(exc)
        return facts
    try:
        one = lambda sql, *a: con.execute(sql, a).fetchone()[0]  # noqa: E731
        facts.revision = one("SELECT max(version_num) FROM alembic_version")
        state = dict(con.execute("SELECT key, value FROM engine_state").fetchall())
        facts.last_heartbeat_ms = _int(state.get("last_heartbeat_ms"))
        facts.last_clean_stop_ms = _int(state.get("last_clean_stop_ms"))
        facts.files = one("SELECT count(*) FROM files")
        facts.files_missing = one("SELECT count(*) FROM files WHERE status = 'missing'")
        facts.files_moved = one("SELECT count(*) FROM files WHERE status = 'moved_probable'")
        facts.files_baseline = one("SELECT count(*) FROM files WHERE baseline = 1")
        since = now_ms - DAY_MS
        facts.file_events_24h = one("SELECT count(*) FROM file_events WHERE ts >= ?", since)
        facts.last_file_event_ms = one("SELECT max(ts) FROM file_events")
        facts.context_rows_24h = one("SELECT count(*) FROM context_log WHERE ts >= ?", since)
        facts.last_context_ms = one("SELECT max(ts) FROM context_log")
        facts.titles_redacted = one("SELECT count(*) FROM context_log WHERE title_redacted = 1")
        facts.origins = dict(
            con.execute("SELECT source, count(*) FROM file_origins GROUP BY source").fetchall()
        )
    except sqlite3.Error as exc:
        facts.error = str(exc)
    finally:
        con.close()
    return facts


def _int(value: object) -> int | None:
    try:
        return int(value) if value is not None else None  # type: ignore[call-overload]
    except (TypeError, ValueError):
        return None


# ------------------------------------------------------------------ checks


def _engine_state(snap: dict[str, Any] | None, db: DbFacts | None, now_ms: int) -> EngineState:
    if snap is None:
        return "not_responding" if db is not None and db.last_heartbeat_ms else "never_run"
    if snap.get("stopped"):
        return "stopped"
    interval_ms = float(snap.get("status_interval_s") or health.STATUS_INTERVAL_S) * 1000
    written = _int(snap.get("written_at_ms")) or 0
    return "running" if now_ms - written <= STALE_FACTOR * interval_ms else "not_responding"


def _component_detail(key: str, c: dict[str, Any]) -> str:
    n = lambda k: f"{int(c.get(k) or 0):,}"  # noqa: E731
    match key:
        case "writer":
            return f"{n('committed')} writes | {n('pending')} pending | {n('failed')} failed"
        case "window_collector":
            hooks = "hooks on" if c.get("hooks") else "hooks off (poll only)"
            return (
                f"{hooks} | {n('events')} events | {n('polls')} polls | "
                f"{n('poll_catches')} poll catches"
            )
        case "idle":
            return f"{n('checks')} checks"
        case "file_watcher":
            extra = (
                f" | {n('overflows')} overflows (recovered by rescan)" if c.get("overflows") else ""
            )
            return (
                f"{n('received')} events | {n('emitted')} passed on | {n('bursts')} bursts{extra}"
            )
        case "rescanner":
            return f"{n('scans')} scans | {n('found')} found"
        case "stability_gate":
            return f"{n('released')} released | {n('waiting')} waiting | {n('forced')} forced"
        case "downloads":
            return (
                f"{n('completed')} completed | {n('pending')} in progress | "
                f"{n('abandoned')} abandoned"
            )
        case "pipeline":
            return (
                f"{n('recorded')} recorded | {n('moved')} moved | {n('followed')} found again | "
                f"{n('deleted')} deleted | "
                f"{n('excluded')} excluded | {n('paused')} dropped while paused"
            )
        case "hashes":
            busy = f" | {n('postponed')} times postponed (PC busy)" if c.get("postponed") else ""
            moved = f" | {n('matched')} probably moved" if c.get("matched") else ""
            return f"{n('hashed')} hashed | {n('waiting')} waiting{moved}{busy}"
        case "text":
            if not c.get("folders"):
                return "off"
            busy = f" | {n('postponed')} times postponed (PC busy)" if c.get("postponed") else ""
            broken = " | reading does not work, see the log" if c.get("not_working") else ""
            return (
                f"{n('read')} files read | {n('waiting')} waiting | "
                f"{n('unreadable')} cannot be read{broken}{busy}"
            )
        case "database_file":
            if c.get("alive") is False:
                return f"DAMAGED: {c.get('last_error')} | {GO_BACK}"
            return "sound" if c.get("checked_ms") else "not checked yet"
        case "backups":
            if not c.get("kept"):
                return "none yet"
            size = f"{int(c.get('bytes') or 0) / 1e6:,.0f} MB"
            return f"{n('kept')} kept ({size}) | newest {c.get('newest')}"
        case "retention":
            if c.get("last_run_ms") is None:
                return "not run yet"
            cleared = f"{n('context_titles')} + {n('screenshot_titles')}"
            if c.get("decision_titles") is not None:  # older engines did not report it
                cleared += f" + {n('decision_titles')}"
            if c.get("search_titles") is not None:
                cleared += f" + {n('search_titles')}"
            return f"last pass cleared {cleared} titles"
        case "web":
            return f"port {c['port']} (open it: magnet open)" if c.get("port") else ""
        case "tray" if "shown" in c:
            return "shown" if c["shown"] else "waiting for the Windows taskbar"
    return ""


def _component_checks(snap: dict[str, Any]) -> list[Check]:
    checks: list[Check] = []
    for key, c in (snap.get("components") or {}).items():
        name = LABELS.get(key, key)
        detail = _component_detail(key, c)
        errors = int(c.get("errors") or 0) + int(c.get("failed") or 0)
        errors += int(c.get("stat_errors") or 0) + int(c.get("index_errors") or 0)
        if key == "database_file":
            level: Level = "error" if c.get("alive") is False else "ok"
            checks.append(Check(name, level, detail))
        elif c.get("alive") is False:
            why = detail or c.get("last_error") or "see the log"
            checks.append(Check(name, "error", f"STOPPED | {why}"))
        elif errors:
            last = c.get("last_error")
            checks.append(
                Check(
                    name,
                    "warn",
                    f"{errors:,} errors{f' - last: {last}' if last else ''} | {detail}",
                )
            )
        elif key == "writer" and int(c.get("pending") or 0) >= WRITER_BACKLOG_WARN:
            checks.append(Check(name, "warn", f"falling behind | {detail}"))
        else:
            checks.append(Check(name, "ok", detail))
    for t in snap.get("threads") or []:
        if not t.get("alive"):
            checks.append(Check(f"thread {t.get('name')}", "error", "STOPPED"))
        elif t.get("errors"):
            checks.append(
                Check(
                    f"thread {t.get('name')}",
                    "warn",
                    f"{t['errors']:,} failed runs - last: {t.get('last_error')}",
                )
            )
    for f in snap.get("folders") or []:
        if not f.get("exists"):
            checks.append(Check(f"folder {f.get('name')}", "warn", f"not found: {f.get('path')}"))
    return checks


def _starts(settings: Settings, now_ms: int, seen_ms: int | None) -> list[Check]:
    """What the launcher noted: crashes of the last day, and why Magnet did not start since
    it was last seen (``seen_ms``; None: it runs)."""
    found: list[tuple[int, dict[str, Any]]] = []
    for line in read_startup_log(settings.log_dir / STARTUP_LOG):
        try:
            ts = int(datetime.fromisoformat(str(line.get("ts"))).timestamp() * 1000)
        except ValueError:
            continue
        found.append((ts, line))
    crashes = [(ts, e) for ts, e in found if e.get("msg") == CRASHED and now_ms - ts < DAY_MS]
    checks: list[Check] = []
    if crashes:
        ts, last = crashes[-1]
        times = "once" if len(crashes) == 1 else f"{len(crashes)} times"
        checks.append(
            Check(
                "crashes",
                "warn",
                f"Magnet crashed {times} in the last 24 h, the last time {_local(ts)} "
                f"(code {last.get('code')}) | details: {settings.log_dir / STARTUP_LOG}",
            )
        )
    failed = [(ts, e) for ts, e in found if e.get("msg") == START_FAILED]
    if seen_ms is not None and failed and failed[-1][0] >= seen_ms:
        ts, last = failed[-1]
        error = str(last.get("error"))
        why = next(iter(error.splitlines()), "")
        help_ = f" | {GO_BACK}" if is_damage(error) else ""
        checks.append(Check("last start", "error", f"failed {_local(ts)}: {why}{help_}"))
    return checks


def build_report(settings: Settings, clock: Clock) -> StatusReport:
    now = clock.now_ms()
    snap = health.read_status(settings.data_dir)
    db = read_db_facts(settings, now)
    pause = PauseControl(settings.data_dir, clock).status()
    state = _engine_state(snap, db, now)

    checks: list[Check] = []
    match state:
        case "never_run":
            checks.append(Check("engine", "error", "has never run (start it: magnet run)"))
        case "stopped":
            how = "cleanly" if snap and snap.get("clean_stop") else "after a failed start"
            checks.append(Check("engine", "error", f"not running (stopped {how})"))
        case "not_responding":
            checks.append(
                Check("engine", "error", "not responding - crashed, killed or hung (no clean stop)")
            )
        case "running":
            checks.append(Check("engine", "ok", "running"))
            checks.extend(_component_checks(snap or {}))
            beat = db.last_heartbeat_ms if db is not None else None
            if beat is not None and now - beat > STALE_FACTOR * HEARTBEAT_S * 1000:
                checks.append(
                    Check("database", "error", "heartbeat not written for minutes: writes stalled")
                )
    seen = (_int(snap.get("written_at_ms")) if snap else None) or 0
    checks.extend(_starts(settings, now, None if state == "running" else seen))
    if db is not None and db.error:
        help_ = f" | {GO_BACK}" if is_damage(db.error) else ""
        checks.append(Check("database", "error", f"cannot read: {db.error}{help_}"))
    if pause.corrupt:
        checks.append(Check("pause", "warn", "pause file unreadable - recording stays paused"))

    return StatusReport(
        now_ms=now,
        state=state,
        pid=_int(snap.get("pid")) if snap else None,
        started_at_ms=_int(snap.get("started_at_ms")) if snap else None,
        snapshot_at_ms=_int(snap.get("written_at_ms")) if snap else None,
        clean_stop=bool(snap.get("clean_stop")) if snap and state == "stopped" else None,
        pause=pause,
        db=db,
        checks=checks,
    )


# ------------------------------------------------------------------ text


def _ago(now_ms: int, ms: int | None) -> str:
    if ms is None:
        return "never"
    s = max(0, (now_ms - ms) // 1000)
    if s < 120:
        return f"{s} s ago"
    if s < 7200:
        return f"{s // 60} min ago"
    if s < 2 * 86400:
        return f"{s // 3600} h {s % 3600 // 60:02d} min ago"
    return f"{s // 86400} days ago"


def _local(ms: int) -> str:
    return ms_to_datetime(ms).astimezone().strftime("%Y-%m-%d %H:%M")


def _duration(ms: int) -> str:
    m = ms // 60_000
    return (
        f"{m // 1440}d {m % 1440 // 60}h {m % 60:02d}m"
        if m >= 1440
        else f"{m // 60}h {m % 60:02d}m"
    )


def format_report(r: StatusReport) -> str:
    now = r.now_ms
    head = {
        "running": "running",
        "stopped": "stopped",
        "not_responding": "NOT RESPONDING",
        "never_run": "never run",
    }[r.state]
    lines = [f"Magnet - {head}"]
    if r.state == "running":
        up = f", up {_duration(now - r.started_at_ms)}" if r.started_at_ms else ""
        lines[0] += f" (pid {r.pid}{up})"
        lines.append(f"Status updated: {_ago(now, r.snapshot_at_ms)}")
    elif r.snapshot_at_ms is not None:
        lines.append(f"Last seen: {_ago(now, r.snapshot_at_ms)}")
    if r.pause.paused:
        until = (
            "until: magnet resume" if r.pause.until is None else f"until {_local(r.pause.until)}"
        )
        lines.append(f"Recording: PAUSED {until}")
    else:
        lines.append("Recording: active" if r.state == "running" else "Recording: not paused")

    width = max(len(c.name) for c in r.checks)
    lines.append("")
    lines.append("Health")
    for c in r.checks:
        lines.append(f"  {c.level:<5} {c.name:<{width}}  {c.detail}")

    db = r.db
    lines.append("")
    if db is None:
        lines.append("Database: not created yet")
    elif db.error is None:
        lines.append(f"Database (revision {db.revision})")
        lines.append(
            f"  heartbeat {_ago(now, db.last_heartbeat_ms)} | "
            f"last clean stop {_ago(now, db.last_clean_stop_ms)}"
        )
        moved = f"{db.files_moved:,} probably moved, " if db.files_moved else ""
        lines.append(
            f"  files {db.files:,} ({db.files_missing:,} missing, {moved}"
            f"{db.files_baseline:,} baseline) | file events last 24 h "
            f"{db.file_events_24h:,} (last {_ago(now, db.last_file_event_ms)})"
        )
        lines.append(
            f"  context rows last 24 h {db.context_rows_24h:,} "
            f"(last {_ago(now, db.last_context_ms)}) | "
            f"titles cleared by retention {db.titles_redacted:,}"
        )
        if db.origins:
            lines.append(
                "  origins " + " | ".join(f"{k} {v:,}" for k, v in sorted(db.origins.items()))
            )

    problems = [c for c in r.checks if c.level != "ok"]
    lines.append("")
    lines.append(
        "All collectors healthy." if not problems else f"{len(problems)} problem(s) - see above."
    )
    return "\n".join(lines)
