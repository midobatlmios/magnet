"""M6.5: daily copies of the database, checks, and the way back."""

from __future__ import annotations

import shutil
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing
from io import StringIO
from pathlib import Path

import pytest
from sqlalchemy import Engine, select, update
from sqlalchemy.orm import Session

from magnet import cli
from magnet.core.clock import FakeClock, ms_to_datetime
from magnet.core.config import Settings, load_settings
from magnet.core.errors import DatabaseError
from magnet.core.observations import ContextEvent
from magnet.database import backups, migrate
from magnet.database.backups import KEEP, Backup, DamagedError
from magnet.database.engine import create_db_engine
from magnet.database.lock import WriteLock
from magnet.database.models import ContextLogRow, EngineStateRow, FileOriginRow, FileSearchRow
from magnet.database.repositories import engine_state
from magnet.database.write_queue import WriteQueue
from magnet.engine import status_report
from magnet.engine.safety import FULL_CHECK_MS, SafetyJob
from magnet.privacy.retention import DAY_MS
from magnet.text import permission
from tests.demo import Demo, fill
from tests.web import NOW, Browser

TITLE = "Zanzibar contract draft"


class Home:
    """A data folder with a database in use, and the job that looks after it."""

    def __init__(self, engine: Engine, queue: WriteQueue, db_path: Path) -> None:
        self.engine, self.queue, self.db_path = engine, queue, db_path
        self.clock = FakeClock(NOW)
        self.days = 30
        self.folder = backups.backup_dir(db_path.parent)
        self.job = self.new_job()

    def new_job(self) -> SafetyJob:
        return SafetyJob(
            self.engine, self.queue, self.clock, self.db_path.parent, self.db_path,
            lambda: self.days,
        )  # fmt: skip

    def note(self, value: str) -> None:
        self.queue.call(lambda s: engine_state.put(s, "note", value))

    def kept(self) -> list[str]:
        return [str(b.day) for b in backups.backups(self.folder)]

    def day(self, ago: int = 0) -> str:
        return backups.day_of(self.clock.now_ms() - ago * DAY_MS).isoformat()

    def title(self, ago_days: int) -> None:
        ts = self.clock.now_ms() - ago_days * DAY_MS
        row = ContextLogRow(ts=ts, event=ContextEvent.FOREGROUND, window_title=TITLE)
        self.queue.call(lambda s: s.add(row))


@pytest.fixture
def home(engine: Engine, migrated_db: Path) -> Iterator[Home]:
    queue = WriteQueue(engine).start()
    yield Home(engine, queue, migrated_db)
    queue.stop()


def note_in(path: Path) -> str | None:
    with closing(sqlite3.connect(path)) as con:
        row = con.execute("SELECT value FROM engine_state WHERE key = 'note'").fetchone()
    return row[0] if row else None


def damage(path: Path) -> None:
    """Overwrite one page in the middle, as a bad disk would."""
    page = 4096
    with path.open("r+b") as f:
        f.seek(path.stat().st_size // 2 // page * page)
        f.write(b"\xa5" * page)


def unmatched_index(path: Path) -> None:
    """An index with an old value: only the full check sees it. The index is hidden from
    SQLite while the row changes."""
    with closing(sqlite3.connect(path)) as con:
        con.execute("CREATE TABLE t (a)")
        con.execute("CREATE INDEX i ON t (a)")
        con.execute("INSERT INTO t VALUES (1)")
        row = con.execute("SELECT * FROM sqlite_master WHERE name = 'i'").fetchone()
        con.execute("PRAGMA writable_schema = ON")
        con.execute("DELETE FROM sqlite_master WHERE name = 'i'")
        con.commit()
    with closing(sqlite3.connect(path)) as con:
        con.execute("UPDATE t SET a = 2")
        con.execute("PRAGMA writable_schema = ON")
        con.execute("INSERT INTO sqlite_master VALUES (?, ?, ?, ?, ?)", row)
        con.commit()


# ------------------------------------------------------------------ a copy


def test_a_copy_is_complete_and_one_file(home: Home) -> None:
    """Also what is only in the log file yet, while the engine has the database open."""
    home.note("one")
    made = backups.create(home.db_path, home.folder, NOW)
    assert made == Backup(backups.day_of(NOW), home.folder / f"magnet-{home.day()}.db")
    assert [p.name for p in home.folder.iterdir()] == [made.path.name]
    assert note_in(made.path) == "one" and backups.check(made.path, full=True) is None
    assert [p.name for p in home.folder.iterdir()] == [made.path.name]
    home.note("two")  # the copy is on its own
    assert note_in(made.path) == "one"


def test_one_copy_per_day_and_the_newest_seven_stay(home: Home) -> None:
    home.folder.mkdir()
    others = [home.folder / n for n in ("mine.db", "magnet-old.db", "magnet-2026-13-01.db")]
    for path in others:
        path.write_text("not ours")
    for _ in range(KEEP + 3):
        home.job.run()
        home.job.run()
        home.clock.advance(DAY_MS)
    assert home.kept() == [home.day(ago) for ago in range(KEEP, 0, -1)]
    assert all(p.exists() for p in others)
    assert (home.job.stats.kept, home.job.stats.newest) == (KEEP, home.day(1))
    assert home.job.stats.bytes > 0


def test_days_without_magnet_do_not_cost_copies(home: Home) -> None:
    for _ in range(3):
        home.job.run()
        home.clock.advance(20 * DAY_MS)
    assert len(home.kept()) == 3


def test_an_interrupted_copy_is_cleared_away(home: Home) -> None:
    home.folder.mkdir()
    left = [home.folder / f"magnet-2020-01-01.{end}" for end in ("tmp", "tmp-journal")]
    for path in left:
        path.write_text(TITLE)
    home.job.run()
    assert not any(p.exists() for p in left) and home.kept() == [home.day()]


def test_not_when_the_disk_is_nearly_full(home: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    usage = shutil.disk_usage(home.db_path.parent)
    monkeypatch.setattr(shutil, "disk_usage", lambda _p: usage._replace(free=backups.FREE_BYTES))
    home.job.run()
    assert home.kept() == [] and home.job.stats.errors == 1
    assert "too little free space" in (home.job.stats.last_error or "")
    monkeypatch.undo()
    home.job.run()  # an hour later it works, and the warning goes
    assert home.kept() == [home.day()] and home.job.stats.errors == 0


# ------------------------------------------------------------------ damage


def test_checks(home: Home, tmp_path: Path) -> None:
    fill_big(home)
    copy = backups.create(home.db_path, home.folder, NOW).path
    assert backups.check(copy) is None and backups.check(copy, full=True) is None
    damage(copy)
    assert backups.check(copy) and backups.check(copy, full=True)
    noise = tmp_path / "noise.db"
    noise.write_bytes(b"no database" * 1000)
    assert "not a database" in (backups.check(noise) or "")
    with pytest.raises(sqlite3.OperationalError):  # says nothing about the content
        backups.check(tmp_path / "none.db")


def test_only_the_full_check_compares_the_indexes(tmp_path: Path) -> None:
    path = tmp_path / "i.db"
    unmatched_index(path)
    assert backups.check(path) is None
    assert backups.check(path, full=True) is not None


def fill_big(home: Home) -> None:
    rows = [
        ContextLogRow(ts=NOW, event=ContextEvent.POLL, process_name=f"p{n}" * 9)
        for n in range(5_000)
    ]
    home.queue.call(lambda s: s.add_all(rows))


def test_a_damaged_database_never_replaces_a_good_copy(home: Home, tmp_path: Path) -> None:
    good = backups.create(home.db_path, home.folder, NOW)
    before = good.path.read_bytes()
    broken = tmp_path / "broken" / "magnet.db"
    broken.parent.mkdir()
    fill_big(home)
    later = backups.create(home.db_path, tmp_path / "x", NOW).path
    shutil.copyfile(later, broken)
    damage(broken)
    with pytest.raises(DamagedError):
        backups.create(broken, home.folder, NOW)
    assert good.path.read_bytes() == before
    assert [p.name for p in home.folder.iterdir()] == [good.path.name]


def test_damage_is_reported_and_the_copies_stay(
    home: Home, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    for _ in range(KEEP):
        home.job.run()
        home.clock.advance(DAY_MS)
    kept = home.kept()
    real = backups.check

    def check(path: Path, *, full: bool = False) -> str | None:
        return "Tree 7 page 9: broken" if path == home.db_path else real(path, full=full)

    monkeypatch.setattr(backups, "check", check)
    job = home.new_job()  # the next start
    job.run()
    home.clock.advance(DAY_MS)
    job.run()
    assert job.stats.problem == "Tree 7 page 9: broken" and job.stats.errors == 0
    assert home.kept() == kept
    assert [r.message for r in caplog.records].count("the database is damaged") == 1


def test_damage_found_while_copying(home: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    def damaged(*_a: object) -> None:
        raise DamagedError("Tree 7 page 9: broken")

    home.job.run()
    home.clock.advance(DAY_MS)
    monkeypatch.setattr(backups, "create", damaged)
    home.job.run()
    assert home.job.stats.problem == "Tree 7 page 9: broken" and len(home.kept()) == 1


def test_quick_at_each_start_and_full_once_a_week(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    done: list[bool] = []
    answer: list[str | None] = [None]

    def check(path: Path, *, full: bool = False) -> str | None:
        if path == home.db_path:
            done.append(full)
            return answer[0]
        return None

    monkeypatch.setattr(backups, "check", check)

    def runs(job: SafetyJob) -> list[bool]:
        done.clear()
        job.run()
        return list(done)

    assert runs(home.job) == [True]  # never done before
    assert runs(home.job) == []
    assert runs(home.new_job()) == [False]
    home.clock.advance(FULL_CHECK_MS)
    answer[0] = "row 5 missing from index i"
    assert runs(home.job) == [True]
    assert runs(home.job) == [True]  # until it passes
    assert home.job.stats.problem == answer[0]
    answer[0] = None
    assert runs(home.job) == [True] and home.job.stats.problem is None
    assert runs(home.job) == []


# ------------------------------------------------------------------ before a new layout


def test_a_copy_before_the_layout_changes(home: Home) -> None:
    def before() -> Backup | None:
        return backups.before_upgrade(home.db_path, home.folder, NOW)

    assert before() is None  # nothing to change
    home.note("today, earlier")
    backups.create(home.db_path, home.folder, NOW)
    home.note("just before")
    home.engine.dispose()
    migrate.downgrade(home.db_path, "0013")
    made = before()
    assert made is not None and home.kept() == [home.day()]
    assert migrate.current_revision(made.path) == "0013" and note_in(made.path) == "just before"


def test_a_failed_copy_does_not_stop_the_upgrade(
    home: Home, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    assert backups.before_upgrade(tmp_path / "none.db", home.folder, NOW) is None
    assert caplog.records == []
    noise = tmp_path / "noise.db"
    noise.write_bytes(b"no database" * 1000)
    assert backups.before_upgrade(noise, home.folder, NOW) is None
    assert len(caplog.records) == 1


# ------------------------------------------------------------------ what the user asked for


def titles(path: Path) -> int:
    with closing(sqlite3.connect(path)) as con:
        return int(con.execute("SELECT count(window_title) FROM context_log").fetchone()[0])


def test_old_titles_go_from_the_copies_too(home: Home) -> None:
    home.title(ago_days=29)
    home.title(ago_days=1)
    home.job.run()
    copy = backups.backups(home.folder)[0].path
    assert titles(copy) == 2
    home.clock.advance(2 * DAY_MS)
    home.job.run()
    assert titles(copy) == 1
    home.days = 1
    home.job.clear_titles()
    assert titles(copy) == 0 and TITLE.encode() not in copy.read_bytes()
    assert [p.suffix for p in home.folder.iterdir()] == [".db", ".db"]
    assert backups.check(copy, full=True) is None


def test_titles_of_every_kind(home: Home) -> None:
    with Session(home.engine) as s:
        fill(s, NOW)
        s.commit()
    home.job.run()
    copy = backups.backups(home.folder)[0].path
    home.days = 1
    home.clock.advance(40 * DAY_MS)
    home.job.clear_titles()
    engine = create_db_engine(copy)
    with Session(engine) as s:
        assert (
            s.scalars(select(FileSearchRow.title).where(FileSearchRow.title.is_not(None))).all()
            == []
        )
        assert not [r for r in s.scalars(select(FileOriginRow.raw_json)) if r and "Board" in r]
    engine.dispose()
    assert b"Board | Smart Task Manager" not in copy.read_bytes()


def test_one_copy_that_cannot_be_opened_is_reported(home: Home) -> None:
    home.job.run()
    backups.backups(home.folder)[0].path.write_bytes(b"no database" * 1000)
    home.job.run()
    assert home.job.stats.errors == 1 and home.job.stats.problem is None


def test_deleting_the_history_deletes_the_copies(home: Home) -> None:
    home.title(ago_days=1)
    for _ in range(3):
        home.job.run()
        home.clock.advance(DAY_MS)
    replaced = home.folder / "replaced-20270101-000000.db"
    replaced.write_text(TITLE)
    home.queue.call(lambda s: s.execute(update(ContextLogRow).values(window_title=None)))
    home.job.start_over()
    assert home.kept() == [home.day()] and not replaced.exists()
    assert all(TITLE.encode() not in p.read_bytes() for p in home.folder.iterdir())


@pytest.mark.windows
def test_a_copy_that_is_in_use_is_not_silently_kept(home: Home) -> None:
    home.job.run()
    home.clock.advance(DAY_MS)
    home.job.run()
    first, second = (b.path for b in backups.backups(home.folder))
    with first.open("rb"), pytest.raises(DatabaseError, match="still in 1 of the backups"):
        home.job.start_over()
    assert first.exists() and not second.exists()


# ------------------------------------------------------------------ the way back


@pytest.fixture
def settings(home: Home) -> Settings:
    return load_settings(data_dir=home.db_path.parent)


@pytest.fixture
def magnet(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Callable[..., tuple[int, str]]:
    monkeypatch.setenv("MAGNET_DATA_DIR", str(settings.data_dir))

    def run(*args: str) -> tuple[int, str]:
        out = StringIO()
        return cli.main(["db", *args], out, out), out.getvalue()

    return run


def test_going_back_to_a_copy(home: Home, magnet: Callable[..., tuple[int, str]]) -> None:
    assert "No backup yet" in magnet("backups")[1]
    assert magnet("restore")[0] == 1
    for note in ("first", "second"):
        home.note(note)
        home.job.run()
        home.clock.advance(DAY_MS)
    home.note("since then")
    first, second = home.kept()
    code, out = magnet("backups")
    assert code == 0 and out.index(second) < out.index(first)

    with WriteLock(home.db_path.parent):
        code, out = magnet("restore")
        assert code == 1 and "Stop the Magnet engine" in out
    assert note_in(home.db_path) == "since then"

    home.queue.stop()
    home.engine.dispose()
    code, out = magnet("restore")
    assert code == 0 and second in out and note_in(home.db_path) == "second"
    (aside,) = home.folder.glob("replaced-*.db")
    assert str(aside) in out and note_in(aside) == "since then"
    assert magnet("restore", first)[0] == 0 and note_in(home.db_path) == "first"
    assert magnet("restore", "2020-01-01")[0] == 1
    assert home.kept() == [first, second]  # a copy can be used again
    assert backups.check(home.db_path, full=True) is None


def test_a_restored_copy_reads_no_text(
    home: Home, magnet: Callable[..., tuple[int, str]], tmp_path: Path
) -> None:
    """The folder was turned off after the copy was made; that must not be undone (D73)."""

    def write(*steps: Callable[[Session], object]) -> None:
        with Session(home.engine) as s, s.begin():
            for step in steps:
                step(s)

    folder = tmp_path / "docs"
    folder.mkdir()
    home.note("kept")
    write(
        lambda s: permission.turn_on(s, str(folder)),
        lambda s: permission.leave_out(s, "before", True),
    )
    home.job.run()
    write(permission.turn_all_off, lambda s: permission.leave_out(s, "since", True))
    home.queue.stop()
    home.engine.dispose()
    code, out = magnet("restore")
    assert code == 0 and "is off in all folders" in out and note_in(home.db_path) == "kept"
    engine = create_db_engine(home.db_path)
    with Session(engine) as s:
        assert permission.folders(s) == []
        assert permission.files_left_out(s) == {"before", "since"}
    engine.dispose()
    home.db_path.write_bytes(b"damaged" * 1000)  # the usual reason for a restore
    assert magnet("restore")[0] == 0
    engine = create_db_engine(home.db_path)
    with Session(engine) as s:
        assert permission.folders(s) == []
        assert permission.files_left_out(s) == {"before"}
    engine.dispose()
    assert not list(home.db_path.parent.glob("*.copying*"))


def test_an_old_log_file_does_not_get_into_the_restored_database(
    home: Home, magnet: Callable[..., tuple[int, str]]
) -> None:
    """After a crash the last changes are only in the log beside the database."""
    home.note("in the copy")
    home.job.run()
    home.note("only in the log")
    data = home.db_path.parent
    crashed = data.parent / "crashed"
    shutil.copytree(data, crashed)
    assert (crashed / "magnet.db-wal").stat().st_size > 0
    db, folder = crashed / "magnet.db", crashed / "backups"
    aside = backups.restore(db, folder, backups.find(folder, None), NOW)
    assert note_in(db) == "in the copy"
    assert aside is not None and note_in(aside) == "only in the log"  # nothing is lost


def test_a_damaged_copy_is_refused(home: Home) -> None:
    fill_big(home)
    home.note("now")
    copy = backups.create(home.db_path, home.folder, NOW)
    damage(copy.path)
    home.queue.stop()
    home.engine.dispose()
    with pytest.raises(DatabaseError, match="damaged too"):
        backups.restore(home.db_path, home.folder, copy, NOW)
    assert note_in(home.db_path) == "now"


@pytest.mark.windows
def test_a_database_in_use_is_left_as_it_was(home: Home) -> None:
    home.note("in the copy")
    copy = backups.create(home.db_path, home.folder, NOW)
    home.note("now")
    home.queue.stop()
    home.engine.dispose()
    for name in ("magnet.db", "magnet.db-wal"):
        wal = home.db_path.with_name("magnet.db-wal")
        wal.touch()
        with (home.db_path.parent / name).open("rb"), pytest.raises(DatabaseError, match="nothing"):
            backups.restore(home.db_path, home.folder, copy, NOW)
        assert wal.exists() and note_in(home.db_path) == "now"
        assert not list(home.folder.glob("replaced-*"))
        assert not list(home.db_path.parent.glob("*.restoring"))


def test_a_missing_database_can_be_restored(home: Home) -> None:
    home.note("kept")
    copy = backups.create(home.db_path, home.folder, NOW)
    elsewhere = home.db_path.parent / "new" / "magnet.db"
    elsewhere.parent.mkdir()
    assert backups.restore(elsewhere, home.folder, copy, NOW) is None
    assert note_in(elsewhere) == "kept"


def test_replaced_databases_go_after_some_days(home: Home) -> None:
    home.folder.mkdir()
    stamps = [ms_to_datetime(NOW - d * DAY_MS).strftime("%Y%m%d-%H%M%S") for d in (1, KEEP + 1)]
    new, old = (home.folder / f"replaced-{s}.db" for s in stamps)
    log, other = old.with_name(old.name + "-wal"), home.folder / "replaced-by-me.db"
    for path in (new, old, log, other):
        path.touch()
    home.job.run()
    assert [p.exists() for p in (new, old, log, other)] == [True, False, False, True]


# ------------------------------------------------------------------ what the user sees


def test_the_settings_page_says_where_they_are(s: Session, d: Demo, web: Browser) -> None:
    assert "Once a day Magnet copies" not in web.get("/settings")
    folder = backups.backup_dir(Path(str(s.get_bind().url.database)).parent)  # type: ignore[union-attr]
    backups.create(folder.parent / "magnet.db", folder, NOW)
    page = web.get("/settings")
    assert "Once a day Magnet copies" in page and str(folder) in page and "2026" in page


def test_status_lines() -> None:
    def lines(**components: dict[str, object]) -> dict[str, tuple[str, str]]:
        checks = status_report._component_checks({"components": components})
        return {c.name: (c.level, c.detail) for c in checks}

    fine = lines(
        database_file={"alive": True, "checked_ms": 1},
        backups={"alive": True, "kept": 7, "newest": "2026-12-23", "bytes": 224_000_000},
    )
    assert fine == {
        "database file": ("ok", "sound"),
        "database backups": ("ok", "7 kept (224 MB) | newest 2026-12-23"),
    }
    bad = lines(
        database_file={"alive": False, "last_error": "Tree 7"},
        backups={"alive": True, "errors": 1, "last_error": "DatabaseError: full"},
    )
    level, text = bad["database file"]
    assert level == "error" and text.startswith("DAMAGED: Tree 7") and "magnet db restore" in text
    assert bad["database backups"][0] == "warn" and "full" in bad["database backups"][1]


def test_a_database_that_cannot_be_read_says_how_to_go_back(settings: Settings, home: Home) -> None:
    home.queue.stop()
    home.engine.dispose()
    settings.db_path.write_bytes(b"no database" * 1000)
    for end in ("-wal", "-shm"):
        settings.db_path.with_name(settings.db_path.name + end).unlink(missing_ok=True)
    report = status_report.build_report(settings, FakeClock(NOW))
    (check,) = [c for c in report.checks if c.name == "database"]
    assert check.level == "error" and "magnet db restore" in check.detail


def test_the_time_of_the_full_check_is_kept(home: Home) -> None:
    home.job.run()
    with Session(home.engine) as s:
        assert engine_state.last_full_check_ms(s) == NOW
        assert s.get(EngineStateRow, engine_state.LAST_FULL_CHECK) is not None
