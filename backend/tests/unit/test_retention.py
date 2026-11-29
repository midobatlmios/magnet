"""M1.22 'done when': raw titles cleared after 30 days, tested with a fake clock."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from magnet.core.clock import FakeClock
from magnet.core.observations import ContextEvent
from magnet.database.models import ContextLogRow, FileOriginRow, FileRow, OriginSource
from magnet.database.write_queue import WriteQueue
from magnet.privacy.retention import DAY_MS, RetentionJob, cutoff_ms, redact_batch

T0 = 1_780_000_000_000  # an arbitrary "now" at the start of each test
TITLE = "Bank statement — Jane Doe — Firefox"


@pytest.fixture
def queue(engine: Engine) -> Iterator[WriteQueue]:
    q = WriteQueue(engine).start()
    yield q
    q.stop()


def add_context(engine: Engine, ts: int, title: str | None = TITLE, **kw: object) -> int:
    with Session(engine) as s, s.begin():
        row = ContextLogRow(
            ts=ts,
            event=ContextEvent.FOREGROUND,
            process_name="firefox.exe",
            window_title=title,
            **kw,
        )
        s.add(row)
        s.flush()
        return row.id


def add_screenshot(engine: Engine, arrived: int, raw: dict[str, object] | str | None) -> int:
    with Session(engine) as s, s.begin():
        f = FileRow(
            original_name="Screenshot.png",
            current_path=rf"C:\Shots\{arrived}.png",
            path_key=rf"c:\shots\{arrived}.png",
            first_seen_at=arrived,
            last_seen_at=arrived,
        )
        s.add(f)
        s.flush()
        raw_json = raw if isinstance(raw, str) or raw is None else json.dumps(raw)
        o = FileOriginRow(file_id=f.id, source=OriginSource.SCREENSHOT, raw_json=raw_json)
        s.add(o)
        s.flush()
        return o.id


def context(engine: Engine, row_id: int) -> tuple[str | None, bool, str | None]:
    with Session(engine) as s:
        r = s.get(ContextLogRow, row_id)
        assert r is not None
        return r.window_title, r.title_redacted, r.process_name


def origin_raw(engine: Engine, origin_id: int) -> str | None:
    with Session(engine) as s:
        o = s.get(FileOriginRow, origin_id)
        assert o is not None
        return o.raw_json


def shot_raw(title: str | None, at: int | None) -> dict[str, object]:
    raw: dict[str, object] = {
        "process_name": "Code.exe",
        "exe_path": r"C:\VSCode\Code.exe",
        "window_title": title,
        "window_since_ms": 0,
        "tool": None,
    }
    if at is not None:
        raw["context_at_ms"] = at
    return raw


# ------------------------------------------------------------------ cutoff


def test_cutoff() -> None:
    assert cutoff_ms(T0, 30) == T0 - 30 * DAY_MS
    with pytest.raises(ValueError):
        cutoff_ms(T0, 0)


# ------------------------------------------------------------------ the job, fake clock


def test_titles_cleared_only_once_older_than_30_days(engine: Engine, queue: WriteQueue) -> None:
    clock = FakeClock(T0)
    job = RetentionJob(queue, clock, 30)
    fresh = add_context(engine, T0 - 29 * DAY_MS)
    edge = add_context(engine, T0 - 30 * DAY_MS)  # exactly 30 days: not yet past
    old = add_context(engine, T0 - 31 * DAY_MS)

    assert job.run().context_titles == 1
    assert context(engine, old) == (None, True, "firefox.exe")  # facts other than title kept
    assert context(engine, edge) == (TITLE, False, "firefox.exe")
    assert context(engine, fresh) == (TITLE, False, "firefox.exe")

    clock.advance(1)  # one ms later the edge row is past retention
    assert job.run().context_titles == 1
    assert context(engine, edge)[:2] == (None, True)
    assert context(engine, fresh)[:2] == (TITLE, False)

    clock.advance(DAY_MS)
    assert job.run().context_titles == 1
    assert context(engine, fresh)[:2] == (None, True)

    assert job.run().total == 0  # nothing left; idempotent
    assert job.last_run_ms == clock.now_ms()


def test_rows_without_title_untouched(engine: Engine, queue: WriteQueue) -> None:
    excluded = add_context(engine, T0 - 40 * DAY_MS, title=None, excluded=True)
    assert RetentionJob(queue, FakeClock(T0), 30).run().total == 0
    assert context(engine, excluded) == (None, False, "firefox.exe")


def test_retention_days_setting_respected(engine: Engine, queue: WriteQueue) -> None:
    row = add_context(engine, T0 - 8 * DAY_MS)
    assert RetentionJob(queue, FakeClock(T0), 30).run().total == 0
    assert RetentionJob(queue, FakeClock(T0), 7).run().context_titles == 1
    assert context(engine, row)[:2] == (None, True)


def test_many_rows_cleared_in_batches(engine: Engine, queue: WriteQueue) -> None:
    with Session(engine) as s, s.begin():
        s.add_all(
            ContextLogRow(ts=T0 - 31 * DAY_MS + i, event=ContextEvent.POLL, window_title=TITLE)
            for i in range(25)
        )
    result = RetentionJob(queue, FakeClock(T0), 30, batch_size=10).run()
    assert result.context_titles == 25
    with Session(engine) as s:
        assert s.scalars(select(ContextLogRow.window_title)).all() == [None] * 25


def test_screenshot_context_title_cleared(engine: Engine, queue: WriteQueue) -> None:
    clock = FakeClock(T0)
    job = RetentionJob(queue, clock, 30)
    old = add_screenshot(engine, T0 - 31 * DAY_MS, shot_raw(TITLE, T0 - 31 * DAY_MS))
    new = add_screenshot(engine, T0 - DAY_MS, shot_raw(TITLE, T0 - DAY_MS))

    assert job.run().screenshot_titles == 1
    raw = json.loads(origin_raw(engine, old) or "")
    assert raw["window_title"] is None and raw["title_redacted"] is True
    assert raw["process_name"] == "Code.exe"  # the app is kept, only the title goes
    assert TITLE not in (origin_raw(engine, old) or "")
    assert json.loads(origin_raw(engine, new) or "")["window_title"] == TITLE

    clock.advance(30 * DAY_MS)
    assert job.run().screenshot_titles == 1
    assert json.loads(origin_raw(engine, new) or "")["window_title"] is None
    assert job.run().total == 0


def test_screenshot_age_from_context_time_else_arrival(engine: Engine, queue: WriteQueue) -> None:
    # Arrived long ago but the context was taken recently (re-saved screenshot): kept.
    recent_ctx = add_screenshot(engine, T0 - 60 * DAY_MS, shot_raw(TITLE, T0 - DAY_MS))
    # Older row without context_at_ms: aged by the file's arrival time.
    legacy = add_screenshot(engine, T0 - 31 * DAY_MS, shot_raw(TITLE, None))
    assert RetentionJob(queue, FakeClock(T0), 30).run().screenshot_titles == 1
    assert json.loads(origin_raw(engine, recent_ctx) or "")["window_title"] == TITLE
    assert json.loads(origin_raw(engine, legacy) or "")["window_title"] is None


def test_screenshot_without_title_and_corrupt_json(engine: Engine, queue: WriteQueue) -> None:
    untitled = add_screenshot(engine, T0 - 40 * DAY_MS, shot_raw(None, T0 - 40 * DAY_MS))
    corrupt_new = add_screenshot(engine, T0 - DAY_MS, '{"window_title": "x"')
    corrupt_old = add_screenshot(engine, T0 - 40 * DAY_MS, '{"window_title": "x"')
    titled = add_screenshot(engine, T0 - 40 * DAY_MS, shot_raw(TITLE, T0 - 40 * DAY_MS))
    before = origin_raw(engine, untitled)
    # One corrupt row must not stop the others being cleared.
    assert RetentionJob(queue, FakeClock(T0), 30).run().screenshot_titles == 2
    assert origin_raw(engine, untitled) == before  # nothing to clear
    assert origin_raw(engine, corrupt_new) == '{"window_title": "x"'  # not yet 30 days
    assert origin_raw(engine, corrupt_old) is None  # unreadable + expired: dropped
    assert json.loads(origin_raw(engine, titled) or "")["window_title"] is None


def test_other_origin_sources_untouched(engine: Engine, queue: WriteQueue) -> None:
    oid = add_screenshot(engine, T0 - 40 * DAY_MS, shot_raw(TITLE, T0 - 40 * DAY_MS))
    with Session(engine) as s, s.begin():
        o = s.get(FileOriginRow, oid)
        assert o is not None
        o.source = OriginSource.ZONE_IDENTIFIER
    RetentionJob(queue, FakeClock(T0), 30).run()
    assert json.loads(origin_raw(engine, oid) or "")["window_title"] == TITLE


def test_redact_batch_limit(engine: Engine) -> None:
    for i in range(3):
        add_context(engine, T0 - 40 * DAY_MS + i)
    with Session(engine) as s, s.begin():
        assert redact_batch(s, cutoff_ms(T0, 30), limit=2).context_titles == 2
        assert redact_batch(s, cutoff_ms(T0, 30), limit=2).context_titles == 1
        assert redact_batch(s, cutoff_ms(T0, 30), limit=2).total == 0


# ------------------------------------------------------------------ really gone from disk


def test_cleared_title_not_left_in_database_files(
    engine: Engine, queue: WriteQueue, migrated_db: Path
) -> None:
    """secure_delete + WAL truncate: the old bytes are not recoverable from the files."""
    marker = "ZZ-RETENTION-MARKER-ZZ"
    add_context(engine, T0 - 31 * DAY_MS, title=marker * 20)
    add_screenshot(engine, T0 - 31 * DAY_MS, shot_raw(marker, T0 - 31 * DAY_MS))
    assert RetentionJob(queue, FakeClock(T0), 30, db=engine).run().total == 2
    queue.stop()
    engine.dispose()
    con = sqlite3.connect(migrated_db)
    try:
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        con.close()
    blobs = [migrated_db.read_bytes()]
    wal = migrated_db.with_name(migrated_db.name + "-wal")
    if wal.exists():
        blobs.append(wal.read_bytes())
    assert all(marker.encode() not in b for b in blobs)
