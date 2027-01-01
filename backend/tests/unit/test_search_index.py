"""M4.1: files can be found by name, window title at arrival and origin domain."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path, PureWindowsPath

import pytest
from sqlalchemy import Engine, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from magnet.core.clock import FakeClock
from magnet.core.observations import ContextEvent as E
from magnet.core.observations import FileEventKind, FileObservation
from magnet.database import migrate
from magnet.database.engine import create_db_engine
from magnet.database.models import (
    ContextLogRow,
    FileEventSource,
    FileEventType,
    FileRow,
    FileSearchRow,
    OriginSource,
    is_mapped,
)
from magnet.database.repositories import files as repo
from magnet.database.repositories.files import FileFacts, OriginData
from magnet.database.write_queue import WriteQueue
from magnet.engine.pipeline import FilePipeline
from magnet.files.filetypes import classify
from magnet.files.metadata import FileMetadata
from magnet.privacy.exclusions import ExclusionSet
from magnet.privacy.redaction import PrivacyFilter
from magnet.privacy.retention import DAY_MS, RetentionJob, redact_batch
from magnet.search import index
from magnet.search.index import SearchIndexJob

T = 1_800_000_000_000
DOWNLOADS = r"C:\Users\sam\Downloads"
TITLE = "app.py - atlas-web - Visual Studio Code"


@pytest.fixture
def queue(engine: Engine) -> Iterator[WriteQueue]:
    q = WriteQueue(engine).start()
    yield q
    q.stop()


def window(
    s: Session, ts: int, title: str | None = TITLE, event: E = E.FOREGROUND, app: str | None = None
) -> None:
    s.add(
        ContextLogRow(
            ts=ts, event=event, window_title=title, process_name=app, excluded=title is None
        )
    )
    s.flush()


def record(
    s: Session,
    name: str,
    *origins: OriginData,
    ts: int = T,
    source: FileEventSource = FileEventSource.WATCHER,
    indexed: bool = True,
) -> int:
    facts = FileFacts(path=rf"{DOWNLOADS}\{name}", ts=ts, size=1, origins=origins)
    file_id = repo.record_present(s, facts, FileEventType.CREATED, source)
    if indexed:
        assert index.update(s, file_id)
    return file_id


def find(s: Session, text: str, column: str = "{names title domains}") -> list[int]:
    s.flush()
    sql = "SELECT rowid FROM file_search_fts WHERE file_search_fts MATCH ? ORDER BY rowid"
    return list(s.connection().exec_driver_sql(sql, (f'{column} : "{text}"',)).scalars())


def check_index(s: Session) -> None:
    """FTS5's own check that the index holds exactly the text of ``file_search``."""
    s.connection().exec_driver_sql(
        "INSERT INTO file_search_fts (file_search_fts, rank) VALUES ('integrity-check', 1)"
    )


# ------------------------------------------------------------------ what is found


def test_any_part_of_a_name_in_any_case_with_or_without_accents(engine: Engine) -> None:
    with Session(engine) as s:
        a = record(s, "TaskController_v2.java")
        b = record(s, "Résumé École.pdf")
        c = record(s, "Re\u0301sume\u0301-2.pdf")  # accents as separate characters
        assert find(s, "controller") == [a] and find(s, "TASK") == [a] and find(s, "_v2.j") == [a]
        assert find(s, "resume") == [b, c] and find(s, "RÉSUMÉ") == [b, c]
        assert find(s, "ecole") == [b]
        assert find(s, "missing") == []


def test_a_renamed_file_is_found_by_both_names(engine: Engine) -> None:
    with Session(engine) as s:
        f = record(s, "download (3).pdf")
        new = FileFacts(path=rf"{DOWNLOADS}\contract-atlas.pdf", ts=T + 1, size=1)
        old_path = rf"{DOWNLOADS}\download (3).pdf"
        assert repo.record_moved(s, old_path, new, FileEventSource.WATCHER) == f
        assert index.update(s, f)
        assert find(s, "contract") == [f] and find(s, "download (3)") == [f]
        assert find(s, "pdf contract") == []  # never across two names
        assert not index.update(s, f)  # nothing new: nothing written
        check_index(s)


def test_origin_domains(engine: Engine) -> None:
    zone = OriginData(
        OriginSource.ZONE_IDENTIFIER,
        host_url="https://codeload.GitHub.com/me/atlas/zip/main?token=secret",
        referrer_url="https://www.github.com/me/atlas",
        tab_url="docs.example.com/page",
    )
    broken = OriginData(OriginSource.ZONE_IDENTIFIER, host_url="about:internet", tab_url="http://[")
    with Session(engine) as s:
        f = record(s, "main.zip", zone)
        unknown = record(s, "other.zip", broken)
        row = s.get_one(FileSearchRow, f)
        assert row.domains == "codeload.github.com\ngithub.com\ndocs.example.com"
        assert find(s, "github.com", "domains") == [f]
        assert s.get_one(FileSearchRow, unknown).domains == ""  # "about" is no site
        assert find(s, "secret") == []  # hosts only, never the rest of an address


# ------------------------------------------------------------------ the title at arrival


def title(s: Session, file_id: int) -> tuple[str | None, int | None]:
    row = s.get_one(FileSearchRow, file_id)
    return row.title, row.title_at


def test_title_is_the_window_in_front_at_arrival(engine: Engine) -> None:
    with Session(engine) as s:
        window(s, T - 9_000, "before")
        window(s, T - 5_000)
        window(s, T + 1_000, "after")
        f = record(s, "data.json")
        assert title(s, f) == (TITLE, T - 5_000)
        assert find(s, "atlas-web", "title") == [f]
        window(s, T - 1_000, "written later")
        index.update(s, f)
        assert title(s, f) == (TITLE, T - 5_000)  # set once


@pytest.mark.parametrize("source", [FileEventSource.RESCAN, FileEventSource.STARTUP])
def test_no_title_for_a_file_that_did_not_arrive_live(
    engine: Engine, source: FileEventSource
) -> None:
    with Session(engine) as s:
        window(s, T - 5_000)
        assert title(s, record(s, "data.json", source=source)) == (None, None)


@pytest.mark.parametrize(
    "event", [E.ENGINE_START, E.ENGINE_STOP, E.PAUSED, E.UNPAUSED, E.SUSPEND, E.RESUME]
)
def test_no_title_when_nobody_knows_what_was_in_front(engine: Engine, event: E) -> None:
    with Session(engine) as s:
        window(s, T - 5_000)
        window(s, T - 2_000, None, event)
        assert title(s, record(s, "a.json")) == (None, None)


def test_idle_and_lock_keep_the_title_but_an_excluded_window_has_none(engine: Engine) -> None:
    with Session(engine) as s:
        window(s, T - 5_000)
        window(s, T - 4_000, None, E.IDLE_START)
        window(s, T - 3_000, None, E.LOCK)
        assert title(s, record(s, "a.json")) == (TITLE, T - 5_000)
        window(s, T - 1_000, None)
        assert title(s, record(s, "b.json")) == (None, None)


def test_a_screenshot_has_the_title_it_captured(engine: Engine) -> None:
    def shot(**raw: object) -> OriginData:
        return OriginData(OriginSource.SCREENSHOT, raw=raw)

    with Session(engine) as s:
        window(s, T - 5_000, "Snipping Tool")
        a = record(s, "a.png", shot(window_title=TITLE, context_at_ms=T - 100))
        b = record(s, "b.png", shot(window_title=TITLE))
        c = record(s, "c.png", shot(window_title=None, title_redacted=True))
        assert title(s, a) == (TITLE, T - 100)
        assert title(s, b) == (TITLE, T)
        assert title(s, c) == (None, None)  # not the tool's window


def test_the_app_is_the_one_of_the_same_window(engine: Engine) -> None:
    def app(file_id: int) -> str | None:
        return s.get_one(FileSearchRow, file_id).app

    shot = OriginData(
        OriginSource.SCREENSHOT, raw={"process_name": "Photoshop.exe", "title_redacted": True}
    )
    with Session(engine) as s:
        window(s, T - 5_000, app="Code.exe")
        assert app(record(s, "a.json")) == "code.exe"
        assert app(record(s, "b.json", source=FileEventSource.RESCAN)) is None
        c = record(s, "c.png", shot)  # its title has expired, its app has not
        assert (app(c), title(s, c)) == ("photoshop.exe", (None, None))
        s.add(ContextLogRow(ts=T - 4_000, event=E.FOREGROUND, process_name="Code.exe"))
        d = record(s, "d.json")
        assert (app(d), title(s, d)) == ("code.exe", (None, None))
        window(s, T - 1_000, None)  # an excluded window
        assert app(record(s, "e.json")) is None


# ------------------------------------------------------------------ kept up to date


def pipeline(queue: WriteQueue) -> FilePipeline:
    def metadata(path: str) -> FileMetadata:
        kind = classify(PureWindowsPath(path).suffix, None)
        return FileMetadata(1, T, T, kind, placeholder=False, attributes=0)

    return FilePipeline(
        queue,
        PrivacyFilter(ExclusionSet()),
        [],
        identity=lambda _p: None,
        metadata=metadata,
        zone=lambda _p: None,
        exif=lambda _p: None,
    )


def test_recording_and_renaming_a_file_updates_the_index(engine: Engine, queue: WriteQueue) -> None:
    pipe = pipeline(queue)
    a, b = rf"{DOWNLOADS}\draft.txt", rf"{DOWNLOADS}\final.txt"
    pipe.handle(FileObservation(T, FileEventKind.CREATED, a, DOWNLOADS, source="watcher"))
    pipe.handle(FileObservation(T + 1, FileEventKind.MOVED, a, DOWNLOADS, b, source="watcher"))
    queue.call(lambda _s: None)
    with Session(engine) as s:
        assert s.scalars(select(FileSearchRow.names)).all() == ["draft.txt\nfinal.txt"]
        assert len(find(s, "final")) == 1


def test_a_failed_index_update_keeps_the_file_and_is_made_up_for(
    engine: Engine, queue: WriteQueue, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(_s: Session, _id: int) -> bool:
        raise RuntimeError("index broken")

    pipe = pipeline(queue)
    monkeypatch.setattr(index, "update", fail)
    path = rf"{DOWNLOADS}\kept.txt"
    pipe.handle(FileObservation(T, FileEventKind.CREATED, path, DOWNLOADS, source="watcher"))
    queue.call(lambda _s: None)
    assert (pipe.stats.index_errors, pipe.stats.errors) == (1, 0)
    monkeypatch.undo()
    with Session(engine) as s:
        assert len(s.scalars(select(FileRow)).all()) == 1 and find(s, "kept") == []
    assert SearchIndexJob(queue).run() == 1
    with Session(engine) as s:
        assert len(find(s, "kept")) == 1


def test_job_adds_files_recorded_before_the_index(engine: Engine, queue: WriteQueue) -> None:
    with Session(engine) as s, s.begin():
        window(s, T - 5_000)
        ids = [record(s, f"old-{i}.txt", indexed=False) for i in range(7)]
        ids.append(record(s, "indexed-already.txt"))
    assert SearchIndexJob(queue, batch_size=3).run() == 7
    assert SearchIndexJob(queue, batch_size=3).run() == 0
    with Session(engine) as s:
        assert find(s, "old-") == ids[:7] and find(s, "atlas-web") == ids
        check_index(s)


# ------------------------------------------------------------------ retention (D2a)


def test_expired_titles_leave_the_index_but_names_stay(engine: Engine, queue: WriteQueue) -> None:
    now = T + 30 * DAY_MS
    with Session(engine) as s, s.begin():
        window(s, T - 1)
        old = [record(s, f"old-{i}.txt") for i in range(5)]
        window(s, T + 1, "newer window")
        new = record(s, "new.txt", ts=T + 2)
    # More rows than one batch, and no context titles left to keep the job going.
    result = RetentionJob(queue, FakeClock(now), 30, batch_size=2).run()
    assert (result.context_titles, result.search_titles) == (1, 5)
    with Session(engine) as s:
        assert find(s, "atlas-web") == [] and find(s, "old-") == old
        assert find(s, "newer window") == [new]
        assert title(s, old[0]) == (None, None)
        check_index(s)
        assert redact_batch(s, now - 30 * DAY_MS).total == 0


def test_expired_title_is_erased_from_the_database_file(
    engine: Engine, queue: WriteQueue, migrated_db: Path
) -> None:
    runes = "\u16a0\u16b1\u16c7\u16d2"  # used nowhere else, so every byte is the title's
    with Session(engine) as s, s.begin():
        window(s, T - 1, f"{runes} private")
        for i in range(200):  # enough for the index to be spread over several parts
            record(s, f"file-{i}.txt")

    def on_disk() -> int:
        con = sqlite3.connect(migrated_db)
        try:
            con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            con.close()
        data = migrated_db.read_bytes()
        return sum(data.count(ch.encode()) for ch in runes)

    assert on_disk() > 0
    RetentionJob(queue, FakeClock(T + 30 * DAY_MS), 30, db=engine).run()
    assert on_disk() == 0


# ------------------------------------------------------------------ schema


def test_upgrade_and_downgrade_touch_only_these_tables(migrated_db: Path) -> None:
    def names() -> set[str]:
        eng = create_db_engine(migrated_db)
        try:
            return set(inspect(eng).get_table_names())
        finally:
            eng.dispose()

    newest = names()
    migrate.downgrade(migrated_db, "0011")
    before = names()
    migrate.downgrade(migrated_db, "0009")
    gone = before - names()
    assert {"file_search", "file_search_fts"} <= gone
    assert all(n.startswith("file_search") for n in gone)
    migrate.upgrade(migrated_db)
    assert names() == newest


def test_the_app_is_added_to_an_index_that_already_exists(
    engine: Engine, queue: WriteQueue, migrated_db: Path
) -> None:
    with Session(engine) as s, s.begin():
        window(s, T - 5_000, app="Code.exe")
        f = record(s, "a.txt")
    queue.stop()
    engine.dispose()
    migrate.downgrade(migrated_db, "0010")
    migrate.upgrade(migrated_db)
    with Session(engine) as s:
        assert find(s, "atlas-web") == []
    q = WriteQueue(engine).start()
    try:
        assert SearchIndexJob(q).run() == 1
    finally:
        q.stop()
    with Session(engine) as s:
        assert s.get_one(FileSearchRow, f).app == "code.exe" and find(s, "atlas-web") == [f]
        check_index(s)


def test_title_and_its_time_go_together(engine: Engine) -> None:
    with Session(engine) as s:
        f = record(s, "a.txt", indexed=False)
        s.add(FileSearchRow(file_id=f, names="a.txt", title="x", title_at=None, domains=""))
        with pytest.raises(IntegrityError):
            s.flush()


def test_only_the_full_text_tables_are_hidden_from_alembic() -> None:
    assert not is_mapped("file_search_fts", "table") and not is_mapped(
        "file_search_fts_data", "table"
    )
    assert is_mapped("file_search", "table") and is_mapped(None, "schema")
