"""M1.23: ``magnet status`` — engine state and collector health from status.json + DB."""

from __future__ import annotations

import io
import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.orm import Session

from magnet.cli import EXIT_OK, EXIT_UNHEALTHY, main
from magnet.core.clock import FakeClock, SystemClock
from magnet.core.config import Settings, load_settings
from magnet.core.observations import ContextEvent
from magnet.database import migrate
from magnet.database.engine import create_db_engine
from magnet.database.models import ContextLogRow, FileOriginRow, FileRow, FileStatus, OriginSource
from magnet.database.repositories import engine_state
from magnet.engine import health
from magnet.engine.status_report import build_report, format_report
from magnet.privacy.pause import PauseControl

NOW = 1_780_000_000_000


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    s = load_settings(data_dir=tmp_path / "data")
    s.data_dir.mkdir(parents=True)
    return s


@pytest.fixture
def with_db(settings: Settings, migrated_db: Path) -> Settings:
    shutil.copyfile(migrated_db, settings.db_path)
    return settings


def snap(**over: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "version": 1,
        "pid": 4242,
        "written_at_ms": NOW - 2_000,
        "started_at_ms": NOW - 3_600_000,
        "stopped": False,
        "status_interval_s": 10.0,
        "components": {
            "writer": {"alive": True, "pending": 0, "committed": 120, "failed": 0},
            "window_collector": {"alive": True, "hooks": True, "events": 50, "errors": 0},
            "file_watcher": {"alive": True, "received": 9, "errors": 0, "overflows": 1},
            "pipeline": {"alive": True, "recorded": 3, "errors": 0},
            "retention": {"alive": True, "last_run_ms": NOW, "context_titles": 0},
        },
        "threads": [{"name": "magnet-window-poll", "alive": True, "runs": 700, "errors": 0}],
        "folders": [{"name": "downloads", "path": r"C:\U\Downloads", "exists": True}],
    }
    data.update(over)
    return data


def write(settings: Settings, data: dict[str, Any]) -> None:
    health.write_status(settings.data_dir, data)


def levels(report: Any) -> dict[str, str]:
    return {c.name: c.level for c in report.checks}


# ------------------------------------------------------------------ engine state


def test_never_run(settings: Settings) -> None:
    r = build_report(settings, FakeClock(NOW))
    assert r.state == "never_run" and not r.ok and r.db is None
    text = format_report(r)
    assert "never run" in text and "Database: not created yet" in text


def test_running_and_healthy(settings: Settings) -> None:
    write(settings, snap())
    r = build_report(settings, FakeClock(NOW))
    assert r.state == "running" and r.ok and r.pid == 4242
    assert set(levels(r).values()) == {"ok"}
    text = format_report(r)
    assert "Magnet - running (pid 4242, up 1h 00m)" in text
    assert "1 overflows (recovered by rescan)" in text
    assert "All collectors healthy." in text


def test_stale_snapshot_is_not_responding(settings: Settings) -> None:
    write(settings, snap())
    clock = FakeClock(NOW)
    assert build_report(settings, clock).state == "running"
    clock.advance(27_000)  # written 29 s ago: still within 3 x 10 s
    assert build_report(settings, clock).state == "running"
    clock.advance(2_000)  # 31 s
    r = build_report(settings, clock)
    assert r.state == "not_responding" and not r.ok
    assert "NOT RESPONDING" in format_report(r)


def test_stopped_cleanly_and_failed_start(settings: Settings) -> None:
    write(settings, snap(stopped=True, clean_stop=True))
    r = build_report(settings, FakeClock(NOW + 86_400_000))
    assert r.state == "stopped" and r.clean_stop is True and not r.ok
    assert "stopped cleanly" in r.checks[0].detail
    write(settings, snap(stopped=True, clean_stop=False))
    assert "failed start" in build_report(settings, FakeClock(NOW)).checks[0].detail


def test_heartbeat_but_no_status_file_is_not_responding(with_db: Settings) -> None:
    eng = create_db_engine(with_db.db_path)
    with Session(eng) as s, s.begin():
        engine_state.record_heartbeat(s, NOW - 1_000)
    eng.dispose()
    assert build_report(with_db, FakeClock(NOW)).state == "not_responding"


def test_corrupt_status_file_treated_as_missing(settings: Settings) -> None:
    health.status_path(settings.data_dir).write_text("{not json", encoding="utf-8")
    assert build_report(settings, FakeClock(NOW)).state == "never_run"


# ------------------------------------------------------------------ component checks


def test_dead_component_and_thread_are_errors(settings: Settings) -> None:
    data = snap()
    data["components"]["file_watcher"]["alive"] = False
    data["threads"][0]["alive"] = False
    write(settings, data)
    r = build_report(settings, FakeClock(NOW))
    assert not r.ok
    lv = levels(r)
    assert lv["file watcher"] == "error" and lv["thread magnet-window-poll"] == "error"
    assert "STOPPED" in format_report(r) and "2 problem(s)" in format_report(r)


def test_errors_while_running_are_warnings(settings: Settings) -> None:
    data = snap()
    data["components"]["pipeline"].update(errors=2, last_error=None)
    data["components"]["writer"].update(failed=1, last_error="IntegrityError: x")
    data["threads"][0].update(errors=3, last_error="OSError: y")
    data["folders"][0]["exists"] = False
    write(settings, data)
    r = build_report(settings, FakeClock(NOW))
    assert r.ok  # warnings only
    lv = levels(r)
    assert lv["file pipeline"] == lv["database writer"] == "warn"
    assert lv["thread magnet-window-poll"] == lv["folder downloads"] == "warn"
    assert "last: IntegrityError: x" in format_report(r)


def test_writer_backlog_warns(settings: Settings) -> None:
    data = snap()
    data["components"]["writer"]["pending"] = 5_000
    write(settings, data)
    assert levels(build_report(settings, FakeClock(NOW)))["database writer"] == "warn"


def test_pause_shown(settings: Settings) -> None:
    write(settings, snap())
    clock = FakeClock(NOW)
    PauseControl(settings.data_dir, clock).pause()
    r = build_report(settings, clock)
    assert r.pause.paused and r.ok
    assert "Recording: PAUSED until: magnet resume" in format_report(r)
    PauseControl(settings.data_dir, clock).pause(3_600_000)
    assert "Recording: PAUSED until 20" in format_report(build_report(settings, clock))


def test_corrupt_pause_file_warns(settings: Settings) -> None:
    write(settings, snap())
    (settings.data_dir / "pause.json").write_text("??", encoding="utf-8")
    assert levels(build_report(settings, FakeClock(NOW)))["pause"] == "warn"


# ------------------------------------------------------------------ database facts


def test_db_facts(with_db: Settings) -> None:
    eng = create_db_engine(with_db.db_path)
    with Session(eng) as s, s.begin():
        engine_state.record_heartbeat(s, NOW - 30_000)
        for i, (status, baseline) in enumerate(
            [
                (FileStatus.PRESENT, True),
                (FileStatus.MISSING, False),
                (FileStatus.PRESENT, False),
                (FileStatus.MOVED_PROBABLE, False),
            ]
        ):
            f = FileRow(
                original_name=f"{i}.txt", current_path=f"C:\\{i}.txt", path_key=f"c:\\{i}.txt",
                first_seen_at=NOW, last_seen_at=NOW, status=status, baseline=baseline,
            )  # fmt: skip
            s.add(f)
            s.flush()
            s.add(FileOriginRow(file_id=f.id, source=OriginSource.ZONE_IDENTIFIER))
        s.add_all(
            [
                ContextLogRow(ts=NOW - 1_000, event=ContextEvent.POLL, window_title="t"),
                ContextLogRow(
                    ts=NOW - 2 * 86_400_000, event=ContextEvent.POLL, title_redacted=True
                ),
            ]
        )
    eng.dispose()
    write(with_db, snap())
    r = build_report(with_db, FakeClock(NOW))
    db = r.db
    assert db is not None and db.error is None
    assert db.revision == migrate.head_revision()
    assert (db.files, db.files_missing, db.files_moved, db.files_baseline) == (4, 1, 1, 1)
    assert db.context_rows_24h == 1 and db.last_context_ms == NOW - 1_000
    assert db.titles_redacted == 1 and db.origins == {"zone_identifier": 4}
    assert db.last_heartbeat_ms == NOW - 30_000 and r.ok
    text = format_report(r)
    assert "files 4 (1 missing, 1 probably moved, 1 baseline)" in text
    assert "origins zone_identifier 4" in text
    assert "t" not in {c.detail for c in r.checks}  # no titles in the report


def test_stale_heartbeat_while_running_is_error(with_db: Settings) -> None:
    eng = create_db_engine(with_db.db_path)
    with Session(eng) as s, s.begin():
        engine_state.record_heartbeat(s, NOW - 10 * 60_000)
    eng.dispose()
    write(with_db, snap())
    r = build_report(with_db, FakeClock(NOW))
    assert levels(r)["database"] == "error" and not r.ok


def test_unreadable_db_reported(settings: Settings) -> None:
    settings.db_path.write_bytes(b"this is not a database at all" * 100)
    write(settings, snap())
    r = build_report(settings, FakeClock(NOW))
    assert r.db is not None and r.db.error and levels(r)["database"] == "error"


def test_status_never_writes_the_database(with_db: Settings) -> None:
    before = with_db.db_path.read_bytes()
    build_report(with_db, FakeClock(NOW))
    assert with_db.db_path.read_bytes() == before
    assert not (with_db.data_dir / "magnet.lock").exists()  # no lock taken


# ------------------------------------------------------------------ CLI


def run_cli(settings: Settings, *args: str) -> tuple[int, str]:
    cfg = settings.data_dir / "settings.toml"
    cfg.write_text(f"data_dir = '{settings.data_dir.as_posix()}'\n", encoding="utf-8")
    out = io.StringIO()
    code = main(["--config", str(cfg), "status", *args], out=out, err=io.StringIO())
    return code, out.getvalue()


def test_cli_exit_codes_and_json(settings: Settings) -> None:
    code, text = run_cli(settings)
    assert code == EXIT_UNHEALTHY and "never run" in text
    write(settings, snap(written_at_ms=SystemClock().now_ms()))
    code, text = run_cli(settings, "--json")
    data = json.loads(text)
    assert code == EXIT_OK and data["ok"] is True and data["state"] == "running"
    assert {c["name"] for c in data["checks"]} >= {"engine", "file watcher"}
