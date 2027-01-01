"""M6.7: Magnet can end at any moment (crash, Task Manager, power button).

``scripts/kill_test.py`` kills the real engine at random moments. Here the moments are chosen:
what a kill leaves behind is the files as they are on the disk just then, so a copy of them
("image") taken in the middle of the work is as good as a kill, and much faster.
"""

from __future__ import annotations

import shutil
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import closing
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, event
from sqlalchemy.orm import Session

from magnet.collectors.file_watcher import FileObservation
from magnet.core.config import Settings
from magnet.database import backups, migrate
from magnet.database.engine import create_db_engine
from magnet.database.models import FileEventSource, FileEventType
from magnet.database.repositories import engine_state
from magnet.database.repositories.files import FileFacts, record_present
from magnet.engine import engine as engine_module
from magnet.engine.pipeline import FilePipeline
from magnet.search import index
from tests.demo import fill
from tests.fakes import FakeWindowApi
from tests.integration.test_engine import home, make_engine, settings, wait_for, windows
from tests.web import NOW

__all__ = ["home", "settings", "windows"]  # fixtures

ROOT = Path(__file__).resolve().parents[2]
Rows = list[tuple[Any, ...]]


def look(db: Path, sql: str) -> Rows:
    with closing(sqlite3.connect(db, timeout=10)) as con:
        return con.execute(sql).fetchall()


def sound(db: Path) -> bool:
    return look(db, "PRAGMA integrity_check") == [("ok",)] and not look(
        db, "PRAGMA foreign_key_check"
    )


# ------------------------------------------------------------------ the real thing


@pytest.mark.slow
@pytest.mark.windows
def test_the_engine_is_killed_at_random_moments() -> None:
    done = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "kill_test.py"), "--rounds", "5", "--files", "100"],
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "survived every kill" in done.stdout


# ------------------------------------------------------------------ the database


@pytest.fixture
def at_every_step(tmp_path: Path) -> Iterator[Callable[[Path], list[Path]]]:
    """From the call on, an image of this database at every statement and every commit."""
    images: list[Path] = []
    before: list[bytes] = []
    watched: list[Path] = []

    def take(*_: object) -> None:
        parts = [p for p in (_beside(watched[0], end) for end in ("", "-wal")) if p.exists()]
        content = b"|".join(p.read_bytes() for p in parts)
        if not before or before[-1] != content:
            before.append(content)
            folder = tmp_path / "images" / str(len(images))
            folder.mkdir(parents=True)
            for part in parts:
                shutil.copyfile(part, folder / part.name)
            images.append(folder / watched[0].name)

    names = ("before_cursor_execute", "after_cursor_execute", "commit", "checkin")

    def start(db: Path) -> list[Path]:
        watched.append(db)
        for name in names:
            event.listen(Engine, name, take)
        return images

    yield start
    for name in names:
        if watched:
            event.remove(Engine, name, take)


def _beside(db: Path, end: str) -> Path:
    return db.with_name(db.name + end)


def schema(db: Path) -> Rows:
    """Without the order of the constraints in a table, which Alembic does not keep."""
    rows = look(db, "SELECT type, name, sql FROM sqlite_master ORDER BY type, name")
    return [(kind, name, sorted((sql or "").replace(",", " ").split())) for kind, name, sql in rows]


@pytest.mark.parametrize("old", [None, "0007", "0012"])
def test_killed_during_a_database_update(
    tmp_path: Path, old: str | None, at_every_step: Callable[[Path], list[Path]]
) -> None:
    """The next start does the update again, and nothing is lost."""
    db = tmp_path / "data" / "magnet.db"
    if old is not None:
        migrate.upgrade(db)
        engine = create_db_engine(db)
        with Session(engine) as s:
            fill(s, NOW)
            s.commit()
        engine.dispose()
        migrate.downgrade(db, old)
        files = look(db, "SELECT public_id, current_path, size FROM files ORDER BY id")
        assert files
    images = at_every_step(db)
    migrate.upgrade(db)
    taken = list(images)
    assert len(taken) >= 2
    found = set()
    for image in taken:
        if image.exists() and image.stat().st_size:
            assert sound(image)
        found.add(migrate.current_revision(image))
        assert migrate.upgrade(image) == migrate.head_revision()
        assert sound(image) and schema(image) == schema(db)
        if old is not None:
            now = look(image, "SELECT public_id, current_path, size FROM files ORDER BY id")
            assert now == files
    assert found <= {old, migrate.head_revision()}  # never something in between


def test_a_log_that_was_cut_off_at_any_byte(tmp_path: Path) -> None:
    """A kill while SQLite writes its log: each command is there completely, or not at all."""
    db = tmp_path / "data" / "magnet.db"
    migrate.upgrade(db)
    engine = create_db_engine(db)
    whole = "SELECT (SELECT count(*) FROM files), (SELECT count(*) FROM file_events)"
    states = [look(db, whole)[0]]
    with engine.connect() as keeps_the_log:
        keeps_the_log.exec_driver_sql("SELECT 1 FROM files")
        for n in range(6):
            with Session(engine) as s, s.begin():
                facts = FileFacts(rf"C:\Desktop\{n}.txt", ts=NOW, size=n)
                file_id = record_present(s, facts, FileEventType.CREATED, FileEventSource.WATCHER)
                index.update(s, file_id)
            states.append(look(db, whole)[0])
        log = _beside(db, "-wal").read_bytes()
        image = tmp_path / "image" / "magnet.db"
        image.parent.mkdir()
        found = []
        cuts = [len(log) * n // 80 + n % 3 for n in range(80)] + [len(log)]
        for cut in cuts:
            shutil.copyfile(db, image)
            _beside(image, "-shm").unlink(missing_ok=True)
            _beside(image, "-wal").write_bytes(log[:cut])
            assert sound(image)
            found.append(states.index(look(image, whole)[0]))
    engine.dispose()
    assert found == sorted(found) and set(found) == set(range(len(states)))


# ------------------------------------------------------------------ going back to a backup


def test_killed_while_going_back_to_a_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = tmp_path / "data"
    db, folder = data / "magnet.db", backups.backup_dir(data)
    migrate.upgrade(db)
    engine = create_db_engine(db)

    def note(value: str) -> None:
        with Session(engine) as s, s.begin():
            engine_state.put(s, "note", value)

    def noted(path: Path) -> str:
        return str(look(path, "SELECT value FROM engine_state WHERE key = 'note'")[0][0])

    note("in the copy")
    copy = backups.create(db, folder, NOW)
    note("only in the log")
    crashed = tmp_path / "crashed"
    shutil.copytree(data, crashed)  # so the old log is still there
    engine.dispose()

    images: list[Path] = []
    db, folder = crashed / "magnet.db", backups.backup_dir(crashed)

    def image() -> None:
        images.append(tmp_path / "images" / str(len(images)))
        shutil.copytree(crashed, images[-1])

    def step(work: Callable[[], object]) -> object:
        image()
        done = work()
        image()
        return done

    real = shutil.copyfile

    def half(source: Path, to: Path) -> None:
        to.write_bytes(source.read_bytes()[:5_000])
        image()
        real(source, to)

    monkeypatch.setattr(backups, "when_free", step)
    monkeypatch.setattr(shutil, "copyfile", half)  # the module that backups uses too
    backups.restore(db, folder, backups.Backup(copy.day, folder / copy.path.name), NOW)
    monkeypatch.undo()
    image()
    assert len(images) >= 6

    results = []
    for root in images:
        db, folder = root / "magnet.db", backups.backup_dir(root)
        backups.finish_restore(db, folder, NOW + 60_000)
        results.append(noted(db))  # there is always a database, never an empty one
        aside = list(folder.glob("replaced-*.db"))
        if results[-1] == "in the copy":
            assert [noted(p) for p in aside] == ["only in the log"]  # with its log
        else:
            assert aside == []  # nothing had happened yet
        assert sound(db)
        left = {p.name for p in root.iterdir()} - {"magnet.db", "backups"}
        assert left <= {"magnet.db-wal", "magnet.db-shm"}
    assert results == sorted(results, reverse=True) and len(set(results)) == 2
    backups.finish_restore(db, folder, NOW)  # nothing to do
    assert noted(db) == "in the copy"


# ------------------------------------------------------------------ work of many steps


def known(settings: Settings) -> dict[str, bool]:
    rows = look(settings.db_path, "SELECT current_path, baseline FROM files")
    return {Path(path).name: bool(baseline) for path, baseline in rows}


def image_of(settings: Settings, name: str) -> Settings:
    """The data of a Magnet that is killed now."""
    folder = settings.data_dir.with_name(name)
    in_use = shutil.ignore_patterns("magnet.lock", "status.json*", "*-shm", "*.tmp")
    shutil.copytree(settings.data_dir, folder, ignore=in_use)
    return settings.model_copy(update={"data_dir": folder})


@pytest.mark.windows
def test_killed_during_the_first_look(
    settings: Settings,
    home: dict[str, Path],
    windows: FakeWindowApi,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The old files are still old ones after that: they must not flood the inbox. Also not
    the ones that the user changes or moves before Magnet has stored them."""
    for n in range(5):
        (home["desktop"] / f"old {n}.txt").write_text("x")
    time.sleep(0.05)
    slow = settings.model_copy(update={"stability_interval_s": 30.0})
    engine = make_engine(slow, home, windows).start()
    try:
        killed = image_of(settings, "killed")
        assert known(killed) == {}
        with (home["desktop"] / "old 0.txt").open("a") as f:
            f.write("changed")
        (home["desktop"] / "old 1.txt").rename(home["desktop"] / "old 1 moved.txt")
        (home["desktop"] / "live.txt").write_text("x")
        gate = engine.parts.gate
        assert gate is not None
        # Windows does not report every change of a file, but always a new name.
        seen = {str(home["desktop"] / name) for name in ("old 1 moved.txt", "live.txt")}
        assert wait_for(lambda: seen <= set(gate.waiting_paths()))
    finally:
        engine.stop()
    names = ["old 0.txt", "old 1 moved.txt", "old 2.txt", "old 3.txt", "old 4.txt"]
    assert known(settings) == {**dict.fromkeys(names, True), "live.txt": False}
    first_look = "SELECT count(*) FROM engine_state WHERE key = 'first_look'"
    assert look(settings.db_path, first_look) == [(1,)]  # also a clean stop can be too early
    (home["desktop"] / "new.txt").write_text("saved while Magnet was gone")

    monkeypatch.setattr(engine_module, "FIRST_LOOK_GRACE_MS", 500)
    engine = make_engine(killed, home, windows).start()
    try:
        assert wait_for(lambda: len(known(killed)) == 7)
        new = {"live.txt": False, "new.txt": False}
        assert known(killed) == {**dict.fromkeys(names, True), **new}
        assert wait_for(lambda: look(killed.db_path, first_look) == [(0,)])  # finished
    finally:
        engine.stop()


@pytest.mark.windows
def test_an_old_file_moves_just_before_it_is_stored(
    settings: Settings,
    home: dict[str, Path],
    windows: FakeWindowApi,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The watcher reports that about two seconds later. Found by the kill test."""
    old, moved = home["desktop"] / "old.txt", home["desktop"] / "moved.txt"
    old.write_text("x")
    time.sleep(0.05)
    real = FilePipeline.handle

    def handle(self: FilePipeline, obs: FileObservation) -> Any:
        if obs.path == str(old) and old.exists():
            old.rename(moved)
        return real(self, obs)

    monkeypatch.setattr(FilePipeline, "handle", handle)
    engine = make_engine(settings, home, windows).start()
    try:
        assert wait_for(lambda: known(settings) == {"moved.txt": True})
    finally:
        engine.stop()


@pytest.mark.windows
@pytest.mark.parametrize("everything", [True, False])
def test_killed_while_the_history_is_deleted(
    settings: Settings,
    home: dict[str, Path],
    windows: FakeWindowApi,
    monkeypatch: pytest.MonkeyPatch,
    everything: bool,
) -> None:
    """The next start deletes the rest, also from the backups."""
    (home["desktop"] / "old.txt").write_text("x")
    engine = make_engine(settings, home, windows).start()
    images: list[Settings] = []
    real = engine_module.forget

    def forget(call: Callable[..., int], *, everything: bool) -> int:
        def step(work: Callable[[Session], int]) -> int:
            images.append(image_of(settings, f"killed {len(images)}"))
            return call(work)

        done = real(step, everything=everything)
        images.append(image_of(settings, f"killed {len(images)}"))
        return done

    try:
        (home["desktop"] / "new.txt").write_text("x")
        assert wait_for(lambda: known(settings) == {"old.txt": True, "new.txt": False})
        safety = engine.parts.safety
        assert safety is not None and wait_for(lambda: safety.stats.kept == 1)
        monkeypatch.setattr(engine_module, "forget", forget)
        engine.forget(everything=everything)
        monkeypatch.undo()
    finally:
        engine.stop()

    for killed in (images[0], images[len(images) // 2], images[-1]):
        began = look(killed.db_path, "SELECT max(ts) FROM context_log")[0][0] or 0
        copy = backups.backups(backups.backup_dir(killed.data_dir))[0].path
        assert look(copy, OLD_TITLES.format(began or NOW * 2)) != [(0,)]
        engine = make_engine(killed, home, windows).start()
        try:
            assert wait_for(partial(_finished, killed, copy, began))
            wanted = {"old.txt": True, "new.txt": everything}  # everything: a first day again
            assert wait_for(partial(_same, killed, wanted))
        finally:
            engine.stop()
        assert sound(killed.db_path)


OLD_TITLES = "SELECT count(*) FROM context_log WHERE window_title IS NOT NULL AND ts <= {}"


def _finished(killed: Settings, copy: Path, began: int) -> bool:
    notes = "SELECT count(*) FROM engine_state WHERE key LIKE 'forget%'"
    return (
        look(killed.db_path, notes) == [(0,)] == look(killed.db_path, OLD_TITLES.format(began))
        and copy.exists()
        and look(copy, OLD_TITLES.format(began)) == [(0,)]
    )


def _same(killed: Settings, wanted: dict[str, bool]) -> bool:
    return known(killed) == wanted
