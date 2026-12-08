"""M2.4b: a snapshot keeps the titles that retention clears in the live database."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest
from sqlalchemy import Engine, create_engine, select
from sqlalchemy.orm import Session

from magnet.cli import build_parser, main
from magnet.core.clock import FakeClock
from magnet.core.config import Settings
from magnet.core.observations import ContextEvent, OriginSource
from magnet.database import migrate
from magnet.database.models import (
    ContextLogRow,
    FileEventSource,
    FileEventType,
    FileOriginRow,
    FileRow,
)
from magnet.database.repositories import files as files_repo
from magnet.evaluation import snapshot_cli, snapshots
from magnet.evaluation.evaluate import InboxEngine, evaluate, labels_for
from magnet.evaluation.labels import Label
from magnet.evaluation.replay import Case, ReplayError, cases
from magnet.evaluation.snapshots import SnapshotError, create, find, prepare
from magnet.privacy.retention import redact_batch

DAY = 86_400_000
T = 1_796_000_000_000


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    return tmp_path / "recordings"


def record(db: Engine, n: int, ts: int) -> str:
    """A screenshot taken while a window titled ``title<n>`` was in front."""
    with Session(db) as s, s.begin():
        s.add(
            ContextLogRow(
                ts=ts - 1,
                event=ContextEvent.FOREGROUND,
                process_name="x.exe",
                window_title=f"title{n}",
            )
        )
        facts = files_repo.FileFacts(path=f"C:\\D\\{n}.png", ts=ts)
        fid = files_repo.record_present(s, facts, FileEventType.CREATED, FileEventSource.WATCHER)
        raw = {"window_title": f"title{n}", "window_since_ms": ts - 1, "context_at_ms": ts}
        s.add(FileOriginRow(file_id=fid, source=OriginSource.SCREENSHOT, raw_json=json.dumps(raw)))
        return s.get_one(FileRow, fid).public_id


def clear_titles(db: Engine, before: int) -> None:
    with Session(db) as s, s.begin():
        assert redact_batch(s, before).total


def case(url: str, file: str) -> Case:
    db = create_engine(url)
    try:
        with Session(db) as s:
            return next(cases(s, [file], idle_threshold_ms=1))
    finally:
        db.dispose()


def titles(c: Case) -> tuple[str | None, str | None]:
    """(title in the context log, title kept with the screenshot)"""
    window = c.inputs.file.origins[0].window
    assert window is not None
    return c.inputs.windows[-1].window_title, window.window_title


def test_replay_is_the_same_after_retention(
    engine: Engine, migrated_db: Path, folder: Path
) -> None:
    file = record(engine, 1, T)
    live = f"sqlite+pysqlite:///{migrated_db.as_posix()}"
    before = case(live, file)
    snap = create(migrated_db, folder, T + DAY)
    clear_titles(engine, T + DAY)
    assert titles(case(live, file)) == (None, None)
    assert case(snap.url, file) == before and titles(before) == ("title1", "title1")


def test_new_snapshot_gets_cleared_titles_from_older_ones(
    engine: Engine, migrated_db: Path, folder: Path
) -> None:
    """Three snapshots, 25 days apart: the last one still has every title."""
    files = []
    for n in range(3):
        at = T + n * 25 * DAY
        files.append(record(engine, n, at))
        if n:
            clear_titles(engine, at - DAY)
        snap = create(migrated_db, folder, at + 1000)
        for old in snapshots.snapshots(folder)[:-2]:
            snapshots.delete(old)  # what they held lives on in the newer ones
    for n, file in enumerate(files):
        c = case(snap.url, file)
        assert titles(c) == (f"title{n}", f"title{n}") and c.redacted_titles == 0
    assert snapshots.contents(snap).titles == 3
    with Session(engine) as s:  # the live database is only read
        assert len(s.scalars(select(ContextLogRow.window_title)).all()) == 3
        assert s.scalars(
            select(ContextLogRow.window_title).where(ContextLogRow.window_title.is_not(None))
        ).all() == ["title2"]


def test_titles_never_come_from_another_database(
    engine: Engine, migrated_db: Path, folder: Path, _migrated_template: Path, tmp_path: Path
) -> None:
    other = tmp_path / "other.db"
    other.write_bytes(_migrated_template.read_bytes())
    db = create_engine(f"sqlite+pysqlite:///{other.as_posix()}")
    record(db, 7, T + 5)
    db.dispose()
    create(other, folder, T)
    file = record(engine, 1, T)  # same row ids, another moment
    clear_titles(engine, T + DAY)
    assert titles(case(create(migrated_db, folder, T + DAY).url, file)) == (None, None)


def test_old_snapshot_is_migrated_when_used(
    engine: Engine, migrated_db: Path, folder: Path
) -> None:
    engine.dispose()
    migrate.downgrade(migrated_db, "0004")
    snap = create(migrated_db, folder, T)
    prepare(snap)
    with Session(db := create_engine(snap.url)) as s:
        evaluate(s, InboxEngine(), {}, idle_threshold_ms=1)
    db.dispose()
    assert [p.name for p in folder.iterdir()] == [snap.path.name]
    prepare(snap)  # nothing left to do


def test_labels_newer_than_the_snapshot_are_left_out(
    engine: Engine, migrated_db: Path, folder: Path
) -> None:
    old = record(engine, 1, T)
    snap = create(migrated_db, folder, T + DAY)
    new = record(engine, 2, T + 2 * DAY)
    labels = {old: Label(None, T + 3 * DAY), new: Label(None, T + 3 * DAY)}
    lost = {"lost": Label(None, T)}  # labelled before the snapshot, so it should be there
    with Session(db := create_engine(snap.url)) as s:
        assert labels_for(s, labels, snap.created_at).keys() == {old}
        with pytest.raises(ReplayError, match="lost"):
            evaluate(s, InboxEngine(), labels_for(s, lost, snap.created_at), idle_threshold_ms=1)
    db.dispose()


def test_failed_copy_leaves_nothing(tmp_path: Path, folder: Path) -> None:
    with pytest.raises(SnapshotError, match="has not run"):
        create(tmp_path / "none.db", folder, T)
    broken = tmp_path / "broken.db"
    broken.write_bytes(b"not a database" * 100)
    with pytest.raises(SnapshotError, match="could not make"):
        create(broken, folder, T)
    assert list(folder.iterdir()) == []


def test_commands(engine: Engine, migrated_db: Path, folder: Path) -> None:
    record(engine, 1, T)
    settings = Settings(data_dir=migrated_db.parent)

    def run(*argv: str, at: int = T) -> str:
        out = io.StringIO()
        args = build_parser().parse_args(["eval", *argv])
        assert snapshot_cli.run(args, settings, out, folder, FakeClock(at)) == 0
        return out.getvalue()

    assert "No snapshots" in run("list")
    assert "1 files" in run("snapshot") and "title1" not in run("list")
    with pytest.raises(SnapshotError, match="already exists"):
        run("snapshot")
    run("snapshot", at=T + DAY)
    (folder / "mine.db").write_text("not a snapshot")
    first, second = (s.name for s in snapshots.snapshots(folder))
    assert find(folder, "latest").name == second
    for wrong in ("mine", "..\\db\\magnet", ""):
        with pytest.raises(SnapshotError, match="no snapshot"):
            run("delete", wrong)
    assert "1 snapshot(s) left" in run("delete", first)
    run("delete", "--all")
    assert [p.name for p in folder.iterdir()] == ["mine.db"] and migrated_db.exists()


def test_cli_is_wired(monkeypatch: pytest.MonkeyPatch, folder: Path) -> None:
    monkeypatch.setattr(snapshots, "FOLDER", folder)
    out, err = io.StringIO(), io.StringIO()
    assert main(["eval", "list"], out, err) == 0 and "No snapshots" in out.getvalue()
    assert main(["eval", "snapshot"], out, err) == 1 and "has not run" in err.getvalue()
