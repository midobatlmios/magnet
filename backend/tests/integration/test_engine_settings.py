"""M5.7: the settings page and a real, running engine (temp folders and database)."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from magnet.api.services import Services
from magnet.core.config import Settings, settings_file
from magnet.core.errors import MagnetError
from magnet.core.observations import ContextEvent
from magnet.database.models import ContextLogRow, FileRow
from magnet.engine import engine as module
from magnet.engine import health
from magnet.engine.engine import MagnetEngine
from magnet.privacy import rules
from magnet.privacy.retention import DAY_MS
from tests.fakes import FIREFOX, FakeWindowApi
from tests.integration.test_engine import (  # noqa: F401 - fixtures
    db,
    file_row,
    home,
    make_engine,
    settings,
    wait_for,
    windows,
)
from tests.web import FakeShell

Db = Callable[[], Session]
Home = dict[str, Path]


@pytest.fixture
def engine(
    settings: Settings,  # noqa: F811
    home: Home,  # noqa: F811
    windows: FakeWindowApi,  # noqa: F811
) -> Iterator[MagnetEngine]:
    (home["desktop"] / "cv.pdf").write_bytes(b"from before Magnet")
    running = make_engine(settings, home, windows).start()
    yield running
    running.stop()


@pytest.fixture
def services(engine: MagnetEngine) -> Iterator[Services]:
    found = Services(engine.settings, engine.clock, engine, FakeShell())
    yield found
    found.close()


def seen(db: Db, *names: str) -> bool:  # noqa: F811
    return wait_for(lambda: all(file_row(db, n) is not None for n in names))


def baseline(db: Db) -> dict[str, bool]:  # noqa: F811
    with db() as s:
        rows = s.execute(select(FileRow.original_name, FileRow.baseline)).all()
        return {name: known for name, known in rows}


def test_folders_can_change_while_it_runs(
    services: Services,
    engine: MagnetEngine,
    settings: Settings,  # noqa: F811
    home: Home,  # noqa: F811
    windows: FakeWindowApi,  # noqa: F811
    tmp_path: Path,
    db: Db,  # noqa: F811
) -> None:
    work, scans = tmp_path / "Work", tmp_path / "Scans"
    for folder in (work, scans):
        folder.mkdir()
        (folder / f"old {folder.name}.txt").write_text("years old")
    storage = work / "storage"
    storage.mkdir()
    (storage / "cache.txt").write_text("not worth recording")
    services.write(lambda s: rules.add(s, "path", str(storage), engine.clock.now_ms()))
    services.controls.exclusions_changed()

    services.change_settings(extra_watched_folders=[str(work)])
    (work / "new.txt").write_text("arrives now")
    (home["downloads"] / "still.txt").write_text("the others go on")
    assert seen(db, "cv.pdf", "old Work.txt", "new.txt", "still.txt")
    assert baseline(db) == {
        "cv.pdf": True, "old Work.txt": True, "new.txt": False, "still.txt": False,
    }  # fmt: skip
    assert engine.parts.pipeline is not None
    assert engine.parts.pipeline.stats.excluded == 0  # the scan did not even look in there
    status = health.read_status(settings.data_dir) or {}
    assert str(work) in [f["path"] for f in status["folders"]]
    assert [t.name for t in engine.parts.threads].count("magnet-gate") == 1

    services.change_settings(extra_watched_folders=[])
    (work / "unseen.txt").write_text("not watched any more")
    (home["desktop"] / "later.txt").write_text("watched")
    assert seen(db, "later.txt")
    assert file_row(db, "unseen.txt") is None

    # Added by hand in the file while it was stopped: quiet in the same way.
    engine.stop()
    (home["desktop"] / "meanwhile.txt").write_text("arrived while stopped")
    again = settings.model_copy(update={"extra_watched_folders": [scans]})
    other = make_engine(again, home, windows).start()
    try:
        assert seen(db, "old Scans.txt", "meanwhile.txt")
        found = baseline(db)
        assert found["old Scans.txt"] and not found["meanwhile.txt"]
    finally:
        other.stop()


def test_a_folder_that_fails_leaves_everything_as_it_was(
    services: Services,
    engine: MagnetEngine,
    home: Home,  # noqa: F811
    tmp_path: Path,
    db: Db,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = module.catch_up

    def once(*args: object, **more: object) -> object:
        monkeypatch.setattr(module, "catch_up", real)
        raise OSError("the disk is gone")

    monkeypatch.setattr(module, "catch_up", once)
    with pytest.raises(MagnetError, match="cannot be watched"):
        services.change_settings(extra_watched_folders=[str(tmp_path)])
    assert not settings_file().exists()
    assert services.settings.extra_watched_folders == engine.settings.extra_watched_folders == []
    (home["downloads"] / "after.txt").write_text("x")
    assert seen(db, "after.txt")
    assert [t.name for t in engine.parts.threads].count("magnet-gate") == 1


def test_other_settings_count_at_once(
    services: Services,
    engine: MagnetEngine,
    windows: FakeWindowApi,  # noqa: F811
    db: Db,  # noqa: F811
) -> None:
    p = engine.parts
    assert p.collector is not None and p.attribution is not None
    old = engine.clock.now_ms() - 20 * DAY_MS
    services.write(
        lambda s: s.add(ContextLogRow(ts=old, event=ContextEvent.FOREGROUND, window_title="old"))
    )
    before = p.watcher
    services.change_settings(title_retention_days=10, auto_min_score=0.9)
    assert p.attribution.settings.auto_min_score == 0.9
    assert p.watcher is before  # recording did not stop for that
    with db() as s:
        assert s.scalars(select(ContextLogRow).where(ContextLogRow.ts == old)).one().title_redacted

    services.write(lambda s: rules.add(s, "process", "firefox", engine.clock.now_ms()))
    services.controls.exclusions_changed()
    windows.foreground = FIREFOX
    p.collector.on_foreground(FIREFOX)
    engine.write(lambda s: None)  # after the window's own record
    with db() as s:
        last = s.scalars(select(ContextLogRow).order_by(ContextLogRow.id.desc()).limit(1)).one()
        assert last.excluded and last.process_name is None and last.window_title is None


def test_the_history_can_be_deleted_while_it_runs(
    services: Services,
    engine: MagnetEngine,
    home: Home,  # noqa: F811
    db: Db,  # noqa: F811
) -> None:
    assert engine.parts.collector is not None
    (home["downloads"] / "first.txt").write_text("x")
    assert seen(db, "cv.pdf", "first.txt")

    def windows_known() -> list[str | None]:
        engine.write(lambda s: None)  # what was queued before is written now
        with db() as s:
            query = select(ContextLogRow.window_title).where(
                ContextLogRow.window_title.is_not(None)
            )
            return list(s.scalars(query))

    assert len(windows_known()) == 1
    engine.forget(everything=False)
    assert windows_known() == []
    assert baseline(db) == {"cv.pdf": True, "first.txt": False}
    engine.parts.collector.poll()
    assert len(windows_known()) == 1  # the one in front now

    engine.forget(everything=True)
    assert seen(db, "cv.pdf", "first.txt")  # they are still on the disk
    assert baseline(db) == {"cv.pdf": True, "first.txt": True}
    (home["downloads"] / "second.txt").write_text("x")
    assert seen(db, "second.txt")
    assert not baseline(db)["second.txt"]
    with db() as s:
        assert s.scalar(select(func.count(FileRow.id))) == 3


def test_a_stopped_engine_says_so(engine: MagnetEngine, settings: Settings) -> None:  # noqa: F811
    engine.stop()
    for action in (
        lambda: engine.apply(settings),
        lambda: engine.forget(everything=True),
    ):
        with pytest.raises(MagnetError, match="not running"):
            action()
