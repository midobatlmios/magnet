"""M7.3: each way of deleting, in the running engine. Afterwards the words are in no file of
the data folder, backups included."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from magnet.core.config import Settings
from magnet.core.errors import DatabaseError, MagnetError
from magnet.core.files import when_free
from magnet.database import backups
from magnet.database.models import FileRow
from magnet.engine.engine import MagnetEngine
from magnet.privacy import rules
from magnet.text.permission import files_left_out, folders, leave_out, turn_off, turn_on
from magnet.text.store import FileText, TextStore
from tests.fakes import FakeWindowApi
from tests.integration.test_engine import db, home, make_engine, settings, wait_for, windows

__all__ = ["db", "home", "settings", "windows"]
pytestmark = pytest.mark.windows
WORD = "zyxomatique"


def holds(folder: Path) -> list[str]:
    found = []
    for path in folder.rglob("*"):
        # SQLite locks its -shm file now and then. It holds page numbers, no content.
        if path.is_file() and not path.name.endswith((".lock", "-shm")):
            try:
                if WORD.encode() in when_free(path.read_bytes):
                    found.append(path.name)
            except FileNotFoundError:  # status.json.tmp, for one, lives a moment only
                continue
    return found


@pytest.fixture
def engine(
    settings: Settings, home: dict[str, Path], windows: FakeWindowApi, db: Callable[[], Session]
) -> Iterator[MagnetEngine]:
    """Running, with a backup, and with the text of one file."""
    engine = make_engine(settings, home, windows).start()
    try:
        file = home["downloads"] / "scan.pdf"
        file.write_bytes(b"%PDF-1.4")

        def row() -> FileRow | None:
            with db() as s:
                return s.scalar(select(FileRow).where(FileRow.current_path == str(file)))

        assert wait_for(lambda: row() is not None)
        found = row()
        assert found is not None and found.size is not None and found.fs_modified_at is not None
        engine.write(lambda s: turn_on(s, str(home["downloads"])))
        text = FileText(
            found.id, found.public_id, str(file), found.size, found.fs_modified_at, WORD
        )
        assert engine.parts.text is not None
        engine.parts.text.put(text, 1)
        engine._sweep_text()
        safety = engine.parts.safety
        assert safety is not None and wait_for(lambda: safety.stats.kept == 1)
        safety.start_over()  # a backup made while there is text
        assert holds(settings.data_dir) == ["text.db"]
        assert backups.backups(backups.backup_dir(settings.data_dir))
        yield engine
    finally:
        engine.stop()


@pytest.mark.parametrize("everything", [True, False])
def test_deleting_the_history(
    engine: MagnetEngine, settings: Settings, db: Callable[[], Session], everything: bool
) -> None:
    engine.forget(everything=everything)
    assert holds(settings.data_dir) == []
    with db() as s:
        assert folders(s) == []  # or the text would soon be back


def test_excluding_the_folder(
    engine: MagnetEngine, settings: Settings, home: dict[str, Path]
) -> None:
    engine.write(lambda s: rules.add(s, "path", str(home["downloads"]), 1))
    engine.exclusions_changed()
    assert holds(settings.data_dir) == []


def test_turning_the_folder_off(
    engine: MagnetEngine, settings: Settings, home: dict[str, Path]
) -> None:
    engine.write(lambda s: turn_off(s, str(home["downloads"])))
    engine._sweep_text()
    assert holds(settings.data_dir) == []


def test_changing_the_file(engine: MagnetEngine, settings: Settings, home: dict[str, Path]) -> None:
    (home["downloads"] / "scan.pdf").write_bytes(b"%PDF-1.4 and more")

    def gone() -> bool:
        engine._sweep_text()
        return holds(settings.data_dir) == []

    assert wait_for(gone)


def test_what_a_crash_left_goes_at_the_next_start(
    settings: Settings, home: dict[str, Path], windows: FakeWindowApi
) -> None:
    """The folder was off already, the text still there."""
    store = TextStore(settings.data_dir)
    store.put(FileText(1, "x", str(home["downloads"] / "scan.pdf"), 1, 1, WORD), 1)
    engine = make_engine(settings, home, windows).start()
    try:
        assert wait_for(lambda: holds(settings.data_dir) == [])
    finally:
        engine.stop()


def test_damaged_text_does_not_stop_recording(
    settings: Settings, home: dict[str, Path], windows: FakeWindowApi, db: Callable[[], Session]
) -> None:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    (settings.data_dir / "text.db").write_bytes(b"no database" * 500)
    engine = make_engine(settings, home, windows).start()
    try:
        (home["downloads"] / "new.pdf").write_bytes(b"%PDF-1.4")

        def recorded() -> bool:
            with db() as s:
                return any(p.endswith("new.pdf") for p in s.scalars(select(FileRow.current_path)))

        assert wait_for(recorded)
        assert wait_for(lambda: not (settings.data_dir / "text.db").exists())
    finally:
        engine.stop()


# ------------------------------------------------------------------ from the web page (M7.8)


def test_turned_off_on_the_page(
    engine: MagnetEngine, settings: Settings, home: dict[str, Path]
) -> None:
    engine.write(lambda s: turn_off(s, str(home["downloads"])))
    engine.text_changed()
    assert holds(settings.data_dir) == []


def test_one_file_left_out(
    engine: MagnetEngine, settings: Settings, home: dict[str, Path], db: Callable[[], Session]
) -> None:
    assert engine.parts.text is not None and engine.parts.text_access is not None
    file = engine.parts.text.entries()[0].file
    engine.write(lambda s: leave_out(s, file, True))
    engine.text_changed(file)
    assert holds(settings.data_dir) == [] and engine.parts.text_access.left_out(file)
    with db() as s:
        assert [f.on for f in folders(s)] == [True]  # the others are still read
    engine.forget(everything=False)
    with db() as s:
        assert files_left_out(s) == {file}  # the file is still known
    engine.forget(everything=True)
    with db() as s:
        assert files_left_out(s) == frozenset()


def test_all_text_deleted_on_the_page(
    engine: MagnetEngine, settings: Settings, db: Callable[[], Session]
) -> None:
    engine.forget_text()
    assert holds(settings.data_dir) == [] and not (settings.data_dir / "text.db").exists()
    assert engine.parts.text_access is not None and engine.parts.text_access.folders_on() == ()
    with db() as s:
        assert folders(s) == []
        assert s.scalar(select(FileRow.id)) is not None  # nothing else goes


def test_text_that_cannot_be_removed_now_is_said(
    engine: MagnetEngine,
    settings: Settings,
    home: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(self: TextStore) -> None:
        raise DatabaseError("in use")

    engine.write(lambda s: turn_off(s, str(home["downloads"])))
    with monkeypatch.context() as broken:
        broken.setattr(TextStore, "clear", refuse)
        with pytest.raises(MagnetError, match="tries again in a minute"):
            engine.text_changed()
        assert engine.parts.text_access is not None
        assert engine.parts.text_access.folders_on() == ()  # no more is read all the same
    engine._next_sweep = 0  # the minute is over
    assert wait_for(lambda: holds(settings.data_dir) == [])


def test_not_without_the_engine(engine: MagnetEngine) -> None:
    engine.stop()
    for work in (engine.text_changed, engine.forget_text):
        with pytest.raises(MagnetError, match="not running"):
            work()
