"""M1.24: the plain-SQL ``record_present`` behaves exactly like the ORM version it
replaced (kept here as the reference), for any sequence of file changes."""

from __future__ import annotations

import json
import shutil
from collections.abc import Iterable, Iterator
from pathlib import Path, PureWindowsPath
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session

from magnet.database.engine import create_db_engine
from magnet.database.models import (
    FileEventSource,
    FileEventType,
    FileOriginRow,
    FileRow,
    FileStatus,
    OriginSource,
)
from magnet.database.repositories import files as repo

# ------------------------------------------------------------------ the ORM reference


def orm_origins(session: Session, file_id: int, origins: Iterable[repo.OriginData]) -> None:
    for o in origins:
        row = session.scalars(
            select(FileOriginRow).where(
                FileOriginRow.file_id == file_id, FileOriginRow.source == o.source
            )
        ).first()
        if row is None:
            row = FileOriginRow(file_id=file_id, source=o.source)
            session.add(row)
        row.zone_id = o.zone_id
        row.host_url = o.host_url
        row.referrer_url = o.referrer_url
        row.tab_url = o.tab_url
        row.download_started_at = o.download_started_at
        row.raw_json = json.dumps(o.raw, ensure_ascii=False, sort_keys=True) if o.raw else None


def orm_record_present(
    session: Session, facts: repo.FileFacts, kind: FileEventType, source: FileEventSource
) -> int:
    """The ORM version used until M1.24: the reference the SQL version must match."""
    by_id = repo._by_identity(session, facts.volume_serial, facts.file_id_128)
    row = by_id or repo._by_path(session, facts.path)
    has_identity = facts.volume_serial is not None and facts.file_id_128 is not None
    if (
        row is not None
        and (by_id is not None or not has_identity)
        and row.status is FileStatus.PRESENT
        and row.path_key == repo.path_key(facts.path)
        and row.fs_modified_at is not None
        and row.fs_modified_at == facts.fs_modified_at
        and row.size == facts.size
    ):  # M1.25: nothing changed -> seen again, no event
        row.last_seen_at = max(row.last_seen_at, facts.ts)
        session.flush()
        orm_origins(session, row.id, facts.origins)
        return row.id
    old_path: str | None = None
    if row is None:
        row = FileRow(
            original_name=PureWindowsPath(facts.path).name,
            first_seen_at=facts.ts,
            last_seen_at=facts.ts,
            arrived_while_not_running=facts.arrived_while_not_running,
            baseline=facts.baseline,
            volume_serial=facts.volume_serial,
            file_id_128=facts.file_id_128,
        )
        repo._set_path(row, facts.path)
        session.add(row)
    else:
        if row.path_key != repo.path_key(facts.path):
            old_path = row.current_path
            kind = FileEventType.MOVED
        repo._set_path(row, facts.path)
        row.last_seen_at = max(row.last_seen_at, facts.ts)
        if facts.volume_serial is not None and facts.file_id_128 is not None:
            row.volume_serial, row.file_id_128 = facts.volume_serial, facts.file_id_128
    row.status = FileStatus.PRESENT
    row.size = facts.size
    row.file_type = facts.file_type
    row.fs_created_at = facts.fs_created_at
    row.fs_modified_at = facts.fs_modified_at
    if facts.exif_capture_at is not None:
        row.exif_capture_at = facts.exif_capture_at
    session.flush()
    repo._event(session, row.id, kind, facts.ts, source, old_path=old_path, new_path=facts.path)
    orm_origins(session, row.id, facts.origins)
    return row.id


# ------------------------------------------------------------------ generated histories

PATHS = [r"C:\D\a.pdf", r"C:\D\A.PDF", r"C:\D\Client\a.pdf", r"C:\D\École\b.txt"]
IDS = [None, (7, b"\x01" * 16), (7, b"\x02" * 16), (9, b"\x01" * 16)]

present_op = st.tuples(
    st.just("present"),
    st.sampled_from(PATHS),
    st.sampled_from(IDS),
    st.sampled_from([FileEventType.CREATED, FileEventType.MODIFIED]),
    st.sampled_from([FileEventSource.WATCHER, FileEventSource.RESCAN, FileEventSource.STARTUP]),
    st.integers(0, 5_000),  # size
    st.one_of(st.none(), st.integers(1, 10)),  # exif capture time
    st.booleans(),  # with a zone origin
    st.booleans(),  # baseline
)
delete_op = st.tuples(st.just("delete"), st.sampled_from(PATHS))
move_op = st.tuples(
    st.just("move"), st.sampled_from(PATHS), st.sampled_from(PATHS), st.sampled_from(IDS)
)
history = st.lists(
    # Timestamps out of order on purpose: a rescan can report a file after a later
    # live event (last_seen_at must keep the max).
    st.tuples(
        st.one_of(present_op, present_op, delete_op, move_op), st.booleans(), st.integers(1, 99)
    ),
    min_size=1,
    max_size=25,
)


def apply(session: Session, op: tuple[Any, ...], ts: int, present: Any) -> None:
    if op[0] == "present":
        _, path, ident, kind, source, size, exif, zone, baseline = op
        serial, fid = ident if ident else (None, None)
        origins = (
            (
                repo.OriginData(
                    OriginSource.ZONE_IDENTIFIER, zone_id=3, host_url=f"h{ts}", raw={"n": ts}
                ),
            )
            if zone
            else ()
        )
        facts = repo.FileFacts(
            path=path,
            ts=ts,
            size=size,
            file_type="document",
            fs_created_at=ts - 5,
            fs_modified_at=ts - 1,
            exif_capture_at=exif,
            volume_serial=serial,
            file_id_128=fid,
            baseline=baseline,
            origins=origins,
        )
        present(session, facts, kind, source)
    elif op[0] == "delete":
        repo.record_deleted(session, op[1], ts, FileEventSource.WATCHER)
    else:
        _, old, new, ident = op
        serial, fid = ident if ident else (None, None)
        facts = repo.FileFacts(path=new, ts=ts, size=1, volume_serial=serial, file_id_128=fid)
        repo.record_moved(session, old, facts, FileEventSource.WATCHER)


TABLES = {
    "files": "id, volume_serial, file_id_128, original_name, current_path, path_key, size, "
    "file_type, fs_created_at, fs_modified_at, exif_capture_at, first_seen_at, last_seen_at, "
    "status, in_project_path, arrived_while_not_running, baseline",
    "file_events": "id, file_id, event_type, old_path, new_path, ts, source",
    "file_origins": "file_id, source, zone_id, host_url, referrer_url, tab_url, "
    "download_started_at, raw_json",
}


def dump(engine: Engine) -> dict[str, list[tuple[Any, ...]]]:
    with engine.connect() as c:
        return {
            t: [tuple(r) for r in c.execute(text(f"SELECT {cols} FROM {t} ORDER BY id"))]  # noqa: S608 - fixed names
            for t, cols in TABLES.items()
        }


def reset(engine: Engine) -> None:
    with engine.begin() as c:
        for t in ("file_origins", "file_events", "files"):
            c.execute(text(f"DELETE FROM {t}"))  # noqa: S608 - fixed names


@pytest.fixture
def two_dbs(migrated_db: Path, tmp_path: Path) -> Iterator[tuple[Engine, Engine]]:
    other = tmp_path / "other.db"
    shutil.copyfile(migrated_db, other)
    engines = create_db_engine(migrated_db), create_db_engine(other)
    yield engines
    for e in engines:
        e.dispose()


@settings(
    max_examples=40, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(ops=history)
def test_sql_record_present_matches_orm_reference(
    two_dbs: tuple[Engine, Engine], ops: list[Any]
) -> None:
    sql_db, orm_db = two_dbs
    for e in two_dbs:
        reset(e)
    for engine, present in ((sql_db, repo.record_present), (orm_db, orm_record_present)):
        session = Session(engine, expire_on_commit=False)
        session.begin()
        for op, commit_after, ts in ops:
            # Several commands share one transaction, like a write-queue batch: an ORM
            # command after the SQL one must see fresh rows, not stale loaded objects.
            with session.begin_nested():
                apply(session, op, 1_000 + ts * 10, present)
            if commit_after:
                session.commit()
                session.begin()
        session.commit()
        session.close()
    sql, orm = dump(sql_db), dump(orm_db)
    # Row ids may differ after deletes reset (no AUTOINCREMENT); compare without ids.
    assert [r[1:] for r in sql["files"]] == [r[1:] for r in orm["files"]]
    assert [r[2:] for r in sql["file_events"]] == [r[2:] for r in orm["file_events"]]
    assert [r[1:] for r in sql["file_origins"]] == [r[1:] for r in orm["file_origins"]]


def test_raw_insert_reads_back_through_the_orm(engine: Engine) -> None:
    """Enum strings, booleans and the public id written by SQL are what the ORM expects."""
    with Session(engine) as s, s.begin():
        fid = repo.record_present(
            s,
            repo.FileFacts(
                path=r"C:\D\x.png",
                ts=5,
                size=3,
                volume_serial=1,
                file_id_128=b"\x03" * 16,
                baseline=True,
                origins=(repo.OriginData(OriginSource.SCREENSHOT, raw={"t": "é"}),),
            ),
            FileEventType.CREATED,
            FileEventSource.WATCHER,
        )
    with Session(engine) as s:
        row = s.get(FileRow, fid)
        assert row is not None and row.status is FileStatus.PRESENT and row.baseline is True
        assert len(row.public_id) >= 16 and row.original_name == "x.png"
        o = s.scalars(select(FileOriginRow)).one()
        assert o.source is OriginSource.SCREENSHOT and json.loads(o.raw_json or "") == {"t": "é"}
