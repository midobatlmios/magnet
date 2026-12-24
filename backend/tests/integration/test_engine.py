"""M1.21 'done when': the whole engine on a real temp disk and database.

Only Windows' window / input / known-folder lookups are simulated; the watcher,
download tracker, stability gate, pipeline, write queue, lock, migrations and
SQLite are all real. Nothing touches the user's real folders.
"""

from __future__ import annotations

import ctypes
import hashlib
import io
import json
import os
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path

import pytest
from sqlalchemy import Engine, create_engine, delete, func, select
from sqlalchemy.orm import Session

from magnet.cli import main
from magnet.collectors.known_folders import KNOWN_FOLDER_IDS, is_within
from magnet.core.clock import SystemClock
from magnet.core.config import Settings, load_settings
from magnet.core.observations import ContextEvent
from magnet.database import backups, migrate
from magnet.database.engine import sqlite_url
from magnet.database.lock import LockHeldError, WriteLock
from magnet.database.models import (
    ContextLogRow,
    ExcludedPatternRow,
    ExclusionKind,
    FileEventRow,
    FileEventSource,
    FileEventType,
    FileOriginRow,
    FileRow,
    FileSearchRow,
    FileStatus,
    OriginSource,
    ProjectPathRow,
    ProjectRow,
)
from magnet.database.repositories import engine_state
from magnet.engine import health
from magnet.engine.engine import MagnetEngine
from magnet.engine.hashes import HashJob
from magnet.engine.pipeline import FilePipeline
from magnet.files.identity import FileIdentity, get_identity
from magnet.privacy.pause import PauseControl
from tests.fakes import CODE, FIREFOX, FakeWindow, FakeWindowApi


@dataclass
class FakeFolders:
    paths: dict[str, Path]

    def known_folder_path(self, folder_id: str) -> str | None:
        for name, fid in KNOWN_FOLDER_IDS.items():
            if fid == folder_id and name in self.paths:
                return str(self.paths[name])
        return None


class StillUser:
    def idle_ms(self) -> int:
        return 0

    def is_locked(self) -> bool:
        return False


def wait_for(cond: Callable[[], bool], timeout: float = 20.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.1)
    return cond()


def hash_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """Do not wait until files and PC are quiet. At its usual low priority the job gets no
    turn at all while every core is busy, as in a parallel test run."""
    monkeypatch.setattr("magnet.engine.engine.HASH_INTERVAL_S", 0.2)
    monkeypatch.setattr("magnet.engine.hashes.QUIET_MS", 0)
    monkeypatch.setattr("magnet.engine.hashes.BUSY", 2.0)
    job = partial(HashJob, lower_priority=lambda: None)
    monkeypatch.setattr("magnet.engine.engine.HashJob", job)


@pytest.fixture
def home(tmp_path: Path) -> dict[str, Path]:
    h = tmp_path / "home"
    folders = {
        "desktop": h / "Desktop",
        "downloads": h / "Downloads",
        "pictures": h / "Pictures",
        "screenshots": h / "Pictures" / "Screenshots",
    }
    for p in folders.values():
        p.mkdir(parents=True, exist_ok=True)
    return folders


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return load_settings(data_dir=tmp_path / "data", stability_interval_s=0.2)


@pytest.fixture
def windows() -> FakeWindowApi:
    api = FakeWindowApi(
        windows={
            CODE: FakeWindow(
                11, "api.ts - smart-task-manager - Visual Studio Code", r"C:\VS Code\Code.exe"
            ),
            FIREFOX: FakeWindow(
                22, "Releases · me/smart-task-manager — Mozilla Firefox", r"C:\Mozilla\firefox.exe"
            ),
        }
    )
    api.foreground = CODE
    return api


def make_engine(settings: Settings, home: dict[str, Path], windows: FakeWindowApi) -> MagnetEngine:
    return MagnetEngine(
        settings,
        window_api=windows,
        input_api=StillUser(),
        folder_api=FakeFolders(home),
        use_hooks=False,
        use_defaults=False,
        gate_tick_s=0.05,
    )


@pytest.fixture
def db(settings: Settings) -> Iterator[Callable[[], Session]]:
    eng: Engine | None = None

    def open_session() -> Session:
        nonlocal eng
        if eng is None:
            eng = create_engine(sqlite_url(settings.db_path))
        return Session(eng)

    yield open_session
    if eng is not None:
        eng.dispose()


def file_row(db: Callable[[], Session], name: str) -> FileRow | None:
    with db() as s:
        return s.scalars(select(FileRow).where(FileRow.original_name == name)).first()


def put_zone(path: Path, text: str) -> None:
    if sys.platform == "win32":
        with open(f"{path}:Zone.Identifier", "w", encoding="utf-8", newline="") as fh:  # noqa: PTH123
            fh.write(text)


def test_new_file_becomes_file_event_and_origin_rows(
    settings: Settings, home: dict[str, Path], windows: FakeWindowApi, db: Callable[[], Session]
) -> None:
    (home["desktop"] / "cv.pdf").write_bytes(b"%PDF-1.7 existing")  # before the first start
    engine = make_engine(settings, home, windows).start()
    try:
        assert engine.parts.catch_up is not None and engine.parts.catch_up.first_run
        assert wait_for(lambda: file_row(db, "cv.pdf") is not None)

        # --- the new file: a download with its Zone.Identifier
        dl = home["downloads"] / "smart-task-manager-main.zip"
        dl.write_bytes(b"PK\x03\x04" + bytes(2_000))
        put_zone(
            dl,
            "[ZoneTransfer]\r\nZoneId=3\r\nReferrerUrl=https://github.com/me/smart-task-manager\r\nHostUrl=https://codeload.github.com/me/smart-task-manager/zip/main\r\n",
        )
        assert wait_for(lambda: file_row(db, "smart-task-manager-main.zip") is not None)
        time.sleep(0.5)
    finally:
        engine.stop()

    with db() as s:
        baseline = s.scalars(select(FileRow).where(FileRow.original_name == "cv.pdf")).one()
        assert baseline.baseline and not baseline.arrived_while_not_running

        f = s.scalars(
            select(FileRow).where(FileRow.original_name == "smart-task-manager-main.zip")
        ).one()
        assert not f.baseline
        assert f.file_type == "archive" and f.size == 2_004
        assert f.path_key == str(dl).casefold()
        if sys.platform == "win32":
            assert (
                f.volume_serial is not None
                and f.file_id_128 is not None
                and len(f.file_id_128) == 16
            )
        ev = s.scalars(select(FileEventRow).where(FileEventRow.file_id == f.id)).all()
        assert [(e.event_type, e.source) for e in ev] == [
            (FileEventType.CREATED, FileEventSource.WATCHER)
        ]
        if sys.platform == "win32":
            origin = s.scalars(select(FileOriginRow).where(FileOriginRow.file_id == f.id)).one()
            assert origin.source is OriginSource.ZONE_IDENTIFIER and origin.zone_id == 3
            assert origin.referrer_url == "https://github.com/me/smart-task-manager"

        events = [r.event for r in s.scalars(select(ContextLogRow).order_by(ContextLogRow.id))]
        assert events[0] is ContextEvent.ENGINE_START and events[-1] is ContextEvent.ENGINE_STOP
        assert ContextEvent.POLL in events  # the window in front at start was recorded
        assert engine_state.stopped_cleanly(s)

    with WriteLock(settings.data_dir):  # the engine released its lock
        pass


def test_screenshot_gets_window_context(
    settings: Settings, home: dict[str, Path], windows: FakeWindowApi, db: Callable[[], Session]
) -> None:
    engine = make_engine(settings, home, windows).start()
    try:
        shot = home["screenshots"] / "Screenshot 2026-11-28 223000.png"
        shot.write_bytes(b"\x89PNG\r\n\x1a\n" + bytes(3_000))
        time.sleep(0.5)
        windows.foreground = FIREFOX  # user moves on before the file is processed
        assert engine.parts.collector is not None
        engine.parts.collector.on_foreground(FIREFOX)
        assert wait_for(lambda: file_row(db, shot.name) is not None)
        time.sleep(0.5)
    finally:
        engine.stop()
    with db() as s:
        f = s.scalars(select(FileRow).where(FileRow.original_name == shot.name)).one()
        origin = s.scalars(
            select(FileOriginRow).where(
                FileOriginRow.file_id == f.id, FileOriginRow.source == OriginSource.SCREENSHOT
            )
        ).one()
        raw = json.loads(origin.raw_json or "{}")
        assert raw["process_name"] == "Code.exe"
        assert "smart-task-manager" in raw["window_title"]
        assert raw["context_at_ms"] >= f.first_seen_at  # title retention ages from here


def test_engine_clears_titles_older_than_retention_at_start(
    settings: Settings, home: dict[str, Path], windows: FakeWindowApi, db: Callable[[], Session]
) -> None:
    make_engine(settings, home, windows).start().stop()
    old_ts = SystemClock().now_ms() - 31 * 86_400_000
    with db() as s, s.begin():
        s.add(
            ContextLogRow(
                ts=old_ts,
                event=ContextEvent.FOREGROUND,
                process_name="firefox.exe",
                window_title="old private title",
            )
        )
    engine = make_engine(settings, home, windows).start()
    try:
        job = engine.parts.retention
        assert job is not None
        assert wait_for(lambda: job.last_result is not None)
        assert job.last_result is not None and job.last_result.context_titles == 1
    finally:
        engine.stop()
    with db() as s:
        old = s.scalars(select(ContextLogRow).where(ContextLogRow.ts == old_ts)).one()
        assert old.window_title is None and old.title_redacted
        assert old.process_name == "firefox.exe"
        fresh = s.scalars(
            select(ContextLogRow).where(ContextLogRow.event == ContextEvent.POLL)
        ).all()
        assert fresh and all(r.window_title and not r.title_redacted for r in fresh)


def test_engine_indexes_older_and_new_files_for_search(
    settings: Settings, home: dict[str, Path], windows: FakeWindowApi, db: Callable[[], Session]
) -> None:
    (home["desktop"] / "cv.pdf").write_bytes(b"%PDF-1.7 existing")
    make_engine(settings, home, windows).start().stop()
    with db() as s, s.begin():
        s.execute(delete(FileSearchRow))  # as recorded before the index existed

    def rows() -> dict[str, str | None]:
        with db() as s:
            return {r.names: r.title for r in s.scalars(select(FileSearchRow))}

    engine = make_engine(settings, home, windows).start()
    try:
        assert wait_for(lambda: "cv.pdf" in rows())
        (home["downloads"] / "report.pdf").write_bytes(b"%PDF-1.7 new")
        assert wait_for(lambda: "report.pdf" in rows())
    finally:
        engine.stop()
    assert rows() == {
        "cv.pdf": None,
        "report.pdf": "api.ts - smart-task-manager - Visual Studio Code",
    }


def test_files_that_are_gone_are_found_with_their_last_path(
    settings: Settings, home: dict[str, Path], windows: FakeWindowApi, db: Callable[[], Session]
) -> None:
    """GATE M4: ``magnet search`` finds missing files, with their last known path."""
    config = settings.data_dir.parent / "settings.toml"
    config.write_text(f"data_dir = '{settings.data_dir}'\n", encoding="utf-8")

    def status(name: str) -> FileStatus | None:
        row = file_row(db, name)
        return None if row is None else row.status

    def searched(*words: str) -> str:
        out = io.StringIO()
        assert main(["--config", str(config), "search", *words], out=out, err=out) == 0
        return out.getvalue()

    first, later = home["downloads"] / "atlas-1.pdf", home["desktop"] / "atlas-2.pdf"
    engine = make_engine(settings, home, windows).start()
    try:
        for path in (first, later):
            path.write_bytes(b"%PDF-1.7 " + path.name.encode())
        assert wait_for(lambda: {status(p.name) for p in (first, later)} == {FileStatus.PRESENT})
        first.unlink()  # while Magnet watches
        assert wait_for(lambda: status(first.name) is FileStatus.MISSING)
    finally:
        engine.stop()
    later.unlink()  # while it does not
    engine = make_engine(settings, home, windows).start()
    try:
        assert wait_for(lambda: status(later.name) is FileStatus.MISSING)
        out = searched("atlas")  # also while the engine runs, and without asking for missing ones
    finally:
        engine.stop()
    assert "2 files, newest first:" in out
    for path in (first, later):
        assert f"  last seen {path}  (not there any more)\n" in out
    assert searched("atlas", "--status", "present").endswith("No files found.\n")


@pytest.mark.windows
def test_a_moved_file_keeps_its_record(
    settings: Settings, home: dict[str, Path], windows: FakeWindowApi, db: Callable[[], Session]
) -> None:
    """M6.1: into a project folder that is not watched, while Magnet runs and while it is off."""
    project = home["desktop"].parent / "work" / "atlas"
    project.mkdir(parents=True)
    names = ("live.txt", "off.txt", "renamed-off.txt")

    def place(name: str) -> tuple[str, FileStatus] | None:
        row = file_row(db, name)
        return None if row is None else (row.current_path, row.status)

    engine = make_engine(settings, home, windows).start()
    try:
        with db() as s, s.begin():
            row = ProjectRow(name="Atlas", created_at=1, updated_at=1)
            s.add(row)
            s.flush()
            s.add(ProjectPathRow(project_id=row.id, path=str(project)))
        for name in names:
            (home["downloads"] / name).write_text(name, encoding="utf-8")
        assert wait_for(lambda: all(place(n) is not None for n in names))
        (home["downloads"] / "live.txt").rename(project / "live.txt")
        there = (str(project / "live.txt"), FileStatus.PRESENT)
        assert wait_for(lambda: place("live.txt") == there)
        assert engine.parts.pipeline is not None and engine.parts.pipeline.stats.followed == 1
    finally:
        engine.stop()

    (home["downloads"] / "off.txt").rename(project / "off.txt")
    (home["downloads"] / "renamed-off.txt").rename(home["desktop"] / "Études.txt")
    engine = make_engine(settings, home, windows).start()
    try:
        assert wait_for(lambda: place("off.txt") == (str(project / "off.txt"), FileStatus.PRESENT))
        new = (str(home["desktop"] / "Études.txt"), FileStatus.PRESENT)
        assert wait_for(lambda: place("renamed-off.txt") == new)
        (project / "live.txt").unlink()
        assert engine.parts.rescanner is not None
        assert engine.parts.rescanner.check_followed() == 1
        assert wait_for(lambda: place("live.txt") == (there[0], FileStatus.MISSING))
    finally:
        engine.stop()

    with db() as s:
        assert s.scalars(select(func.count()).select_from(FileRow)).one() == len(names)
        kinds = {
            f.original_name: [
                e.event_type
                for e in s.scalars(
                    select(FileEventRow)
                    .where(FileEventRow.file_id == f.id)
                    .order_by(FileEventRow.id)
                )
            ]
            for f in s.scalars(select(FileRow))
        }
    created, moved = FileEventType.CREATED, FileEventType.MOVED
    assert kinds == {
        "live.txt": [created, moved, FileEventType.DELETED],
        "off.txt": [created, moved],
        "renamed-off.txt": [created, moved],
    }


@pytest.mark.windows
def test_whole_folders_that_leave_and_files_that_come_back(
    settings: Settings,
    home: dict[str, Path],
    windows: FakeWindowApi,
    db: Callable[[], Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """M6.2: Windows reports a folder as one path; a missing file is looked for at the start.
    Every file gets a content hash, and a missing one keeps it."""
    hash_at_once(monkeypatch)
    outside, project = settings.data_dir.parent / "outside", settings.data_dir.parent / "atlas"
    outside.mkdir()
    project.mkdir()
    folder = home["downloads"] / "photos"

    def state(name: str) -> tuple[str, FileStatus, str | None] | None:
        row = file_row(db, name)
        return None if row is None else (row.current_path, row.status, row.sha256)

    def hashed(name: str) -> bool:
        found = state(name)
        return found is not None and found[2] == hashlib.sha256(name.encode()).hexdigest()

    def gone(name: str) -> bool:
        found = state(name)
        return found is not None and found[1] is FileStatus.MISSING

    engine = make_engine(settings, home, windows).start()
    try:
        folder.mkdir()
        for name in ("a.txt", "b.txt"):
            (folder / name).write_bytes(name.encode())
        assert wait_for(lambda: hashed("a.txt") and hashed("b.txt"))
        folder.rename(outside / "photos")
        assert wait_for(lambda: gone("a.txt") and gone("b.txt"))
    finally:
        engine.stop()

    (outside / "photos" / "a.txt").rename(project / "a.txt")
    with db() as s, s.begin():
        row = ProjectRow(name="Atlas", created_at=1, updated_at=1)
        s.add(row)
        s.flush()
        s.add(ProjectPathRow(project_id=row.id, path=str(project)))
    engine = make_engine(settings, home, windows).start()
    try:
        back = (str(project / "a.txt"), FileStatus.PRESENT)
        assert wait_for(lambda: (state("a.txt") or ())[:2] == back)
    finally:
        engine.stop()
    assert gone("b.txt") and hashed("a.txt") and hashed("b.txt")
    with db() as s:
        last = s.scalars(select(FileEventRow).order_by(FileEventRow.id.desc())).first()
    assert last is not None
    assert (last.event_type, last.source) == (FileEventType.MOVED, FileEventSource.RECONCILE)


def test_restart_catches_up_and_respects_exclusions_and_pause(
    settings: Settings, home: dict[str, Path], windows: FakeWindowApi, db: Callable[[], Session]
) -> None:
    make_engine(settings, home, windows).start().stop()  # first run: empty baseline

    # While stopped: a new file arrives, and the user adds an exclusion for .kdbx
    (home["desktop"] / "while-off.docx").write_bytes(b"PK\x03\x04 doc")
    with db() as s, s.begin():
        s.add(ExcludedPatternRow(kind=ExclusionKind.EXTENSION, pattern=".kdbx"))

    engine = make_engine(settings, home, windows).start()
    try:
        assert engine.parts.catch_up is not None and not engine.parts.catch_up.first_run
        assert wait_for(lambda: file_row(db, "while-off.docx") is not None)
        (home["desktop"] / "vault.kdbx").write_bytes(b"secret")
        PauseControl(settings.data_dir, SystemClock()).pause()
        time.sleep(0.3)
        (home["desktop"] / "during-pause.txt").write_text("private", encoding="utf-8")
        time.sleep(4.0)  # long enough for the hold + stability checks
        PauseControl(settings.data_dir, SystemClock()).resume()
        time.sleep(1.0)
    finally:
        engine.stop()

    off = file_row(db, "while-off.docx")
    assert off is not None and off.arrived_while_not_running
    assert file_row(db, "vault.kdbx") is None  # excluded extension: never recorded
    assert file_row(db, "during-pause.txt") is None  # paused: not recorded live (D14)

    # The next start finds the paused-time file (as "arrived while not running"):
    engine = make_engine(settings, home, windows).start()
    try:
        assert wait_for(lambda: file_row(db, "during-pause.txt") is not None)
    finally:
        engine.stop()
    assert file_row(db, "vault.kdbx") is None
    with db() as s:
        events = [r.event for r in s.scalars(select(ContextLogRow).order_by(ContextLogRow.id))]
    assert ContextEvent.PAUSED in events and ContextEvent.UNPAUSED in events


def test_second_engine_refused_while_one_runs(
    settings: Settings, home: dict[str, Path], windows: FakeWindowApi
) -> None:
    first = make_engine(settings, home, windows).start()
    try:
        with pytest.raises(LockHeldError):
            make_engine(settings, home, windows).start()
    finally:
        first.stop()
    second = make_engine(settings, home, windows).start()  # free again
    second.stop()


def test_status_reports_running_engine_then_clean_stop(
    settings: Settings, home: dict[str, Path], windows: FakeWindowApi
) -> None:
    """M1.23: `magnet status` sees the live engine's collectors, then the clean stop."""
    from magnet.engine import health
    from magnet.engine.status_report import build_report, format_report

    clock = SystemClock()
    engine = make_engine(settings, home, windows).start()
    try:
        assert wait_for(lambda: health.read_status(settings.data_dir) is not None)
        (home["downloads"] / "a.txt").write_text("hello", encoding="utf-8")
        assert wait_for(lambda: build_report(settings, clock).db is not None)
        r = build_report(settings, clock)
        assert r.state == "running" and r.ok, format_report(r)
        names = {c.name for c in r.checks}
        assert {
            "engine", "database writer", "window collector", "idle detector", "file watcher",
            "rescanner", "stability gate", "download tracker", "file pipeline", "title retention",
        } <= names  # fmt: skip
        assert not any(n.startswith("thread ") for n in names)  # healthy threads not listed
        raw = health.status_path(settings.data_dir).read_text(encoding="utf-8")
        assert "smart-task-manager" not in raw  # no window titles in the status file
    finally:
        engine.stop()
    r = build_report(settings, clock)
    assert r.state == "stopped" and r.clean_stop is True
    assert "stopped cleanly" in format_report(r)


@pytest.mark.windows
def test_a_move_to_another_drive_is_probable(
    settings: Settings,
    home: dict[str, Path],
    windows: FakeWindowApi,
    db: Callable[[], Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """M6.3: Windows copies the file, with its modified time, and deletes the original.
    The pictures folder plays the part of the other drive."""
    hash_at_once(monkeypatch)
    monkeypatch.setattr("magnet.engine.moved.SETTLED_MS", 0)

    def identity(path: str) -> FileIdentity | None:
        found = get_identity(path)
        there = found is not None and is_within(path, str(home["pictures"]))
        return replace(found, volume_serial=99) if found and there else found

    monkeypatch.setattr(
        "magnet.engine.engine.FilePipeline", partial(FilePipeline, identity=identity)
    )
    old, new = home["downloads"] / "plan.txt", home["pictures"] / "plan.txt"

    def rows() -> dict[str, FileRow]:
        with db() as s:
            return {r.current_path: r for r in s.scalars(select(FileRow))}

    def hashed(path: Path) -> bool:
        found = rows().get(str(path))
        return found is not None and found.sha256 is not None

    engine = make_engine(settings, home, windows).start()
    try:
        old.write_bytes(b"the plan")
        os.utime(old, (1_700_000_000, 1_700_000_000))
        assert wait_for(lambda: hashed(old))
        assert ctypes.windll.kernel32.CopyFileW(str(old), str(new), True)
        assert wait_for(lambda: hashed(new))
        old.unlink()
        assert wait_for(lambda: rows()[str(old)].status is FileStatus.MOVED_PROBABLE)
        assert engine.parts.moved is not None and engine.parts.moved.matched == 1
    finally:
        engine.stop()
    found = rows()
    assert found[str(old)].moved_to_id == found[str(new)].id
    assert found[str(new)].status is FileStatus.PRESENT


@pytest.mark.windows
def test_the_engine_makes_backups_and_deletes_them_with_the_history(
    settings: Settings, home: dict[str, Path], windows: FakeWindowApi, db: Callable[[], Session]
) -> None:
    """M6.5: also before the database gets a new layout."""
    migrate.upgrade(settings.db_path)
    migrate.downgrade(settings.db_path, "0013")
    folder = backups.backup_dir(settings.data_dir)

    def revisions() -> list[str | None]:
        return [migrate.current_revision(b.path) for b in backups.backups(folder)]

    engine = make_engine(settings, home, windows).start()
    try:
        assert revisions() == ["0013"]
        safety = engine.parts.safety
        assert safety is not None and wait_for(lambda: safety.stats.kept == 1)
        assert safety.stats.problem is None and safety.stats.errors == 0
        engine.forget(everything=True)
        assert revisions() == [migrate.head_revision()]
        found = health.read_status(settings.data_dir)
        assert found is not None and found["components"]["database_file"]["alive"]
        assert found["components"]["backups"]["kept"] == 1
    finally:
        engine.stop()
