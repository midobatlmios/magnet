"""M7.6: the running engine reads real files, with the real processes."""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterator
from functools import partial
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from magnet.core.config import Settings
from magnet.engine.engine import MagnetEngine
from magnet.engine.texts import TextJob
from magnet.text.permission import turn_off, turn_on
from magnet.text.store import TextStore
from tests import documents as make
from tests.fakes import FakeWindowApi
from tests.integration.test_engine import (
    db,
    file_row,
    home,
    make_engine,
    settings,
    wait_for,
    windows,
)
from tests.integration.test_text_deletion import holds
from tests.pictures import picture, saved, scan

__all__ = ["db", "home", "settings", "windows"]
pytestmark = pytest.mark.windows
WORD = "zyxomatique"


def read_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """Do not wait until files and PC are quiet, and do not save CPU time."""
    monkeypatch.setattr("magnet.engine.engine.READ_INTERVAL_S", 0.2)
    monkeypatch.setattr("magnet.engine.texts.QUIET_MS", 0)
    monkeypatch.setattr("magnet.engine.texts.BUSY", 2.0)
    monkeypatch.setattr("magnet.engine.texts.SAVED_S", 1e6)
    job = partial(TextJob, lower_priority=lambda: None)
    monkeypatch.setattr("magnet.engine.engine.TextJob", job)


@pytest.fixture
def engine(
    settings: Settings,
    home: dict[str, Path],
    windows: FakeWindowApi,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[MagnetEngine]:
    read_at_once(monkeypatch)
    engine = make_engine(settings, home, windows).start()
    try:
        yield engine
    finally:
        engine.stop()


def turn(engine: MagnetEngine, how: Callable[[Session, str], str], folder: Path) -> None:
    engine.write(lambda s: how(s, str(folder)))
    engine._sweep_text()


def body(engine: MagnetEngine, db: Callable[[], Session], name: str) -> str | None:
    row = file_row(db, name)
    assert engine.parts.text is not None
    return None if row is None else engine.parts.text.body(row.public_id)


def test_from_the_file_to_the_text(
    engine: MagnetEngine, home: dict[str, Path], settings: Settings, db: Callable[[], Session]
) -> None:
    down = home["downloads"]
    files = {
        "note.txt": WORD.encode(),
        "letter.docx": make.docx(make.paragraph(WORD)),
        "invoice.pdf": make.pdf(f"{WORD} with enough letters on it"),
        "shot.png": saved(picture(lines=("Facture 88213",))),
        "scan.pdf": saved(scan("Facture 88213"), "PDF"),
        "broken.pdf": b"%PDF-1.4 nope",
    }
    for name, data in files.items():
        (down / name).write_bytes(data)
    assert wait_for(lambda: all(file_row(db, name) for name in files))
    time.sleep(1)
    assert holds(settings.data_dir) == []  # every folder is off
    assert engine.parts.texts is not None and engine.parts.texts.stats.folders == 0

    turn(engine, turn_on, down)
    stats = engine.parts.texts.stats
    assert wait_for(lambda: stats.read == 5 and stats.unreadable == 1 and not stats.waiting, 90)
    for name in ("note.txt", "letter.docx", "invoice.pdf"):
        assert WORD in (body(engine, db, name) or ""), name
    for name in ("shot.png", "scan.pdf"):
        assert "88213" in (body(engine, db, name) or ""), name
    assert holds(settings.data_dir) == ["text.db"]  # not in the log, the status or magnet.db
    engine._write_status()
    shown = json.loads((settings.data_dir / "status.json").read_text())["components"]["text"]
    assert (shown["read"], shown["unreadable"], shown["folders"]) == (5, 1, 1)

    # A change: the old text goes at once, without the sweep of every ten minutes.
    (down / "note.txt").write_text("something else now")
    assert wait_for(lambda: body(engine, db, "note.txt") == "something else now")
    # A file that leaves the folder is not Magnet's to read any more.
    (down / "letter.docx").rename(home["desktop"] / "letter.docx")
    assert wait_for(lambda: body(engine, db, "letter.docx") is None)

    turn(engine, turn_off, down)
    time.sleep(1)
    assert not TextStore(settings.data_dir).path.exists()


def test_the_engine_stops_in_the_middle_of_a_file(
    engine: MagnetEngine,
    home: dict[str, Path],
    db: Callable[[], Session],
) -> None:
    job = engine.parts.texts
    assert job is not None
    process = job._reader.documents
    process.command = [
        process.command[0],
        "-c",
        "import sys, time; print('ready', flush=True); time.sleep(60)",
    ]
    (home["downloads"] / "note.txt").write_text(WORD)
    assert wait_for(lambda: file_row(db, "note.txt") is not None)
    turn(engine, turn_on, home["downloads"])
    assert wait_for(lambda: process.pid is not None)
    time.sleep(0.5)
    start = time.monotonic()
    engine.stop()
    assert time.monotonic() - start < 15
    assert process.pid is None and not TextStore(engine.settings.data_dir).path.exists()
