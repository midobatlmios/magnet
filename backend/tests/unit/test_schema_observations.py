"""M1.1: observation tables, constraints and default privacy exclusions."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine, inspect, select, text
from sqlalchemy.exc import IntegrityError, StatementError
from sqlalchemy.orm import Session

from magnet.database import migrate
from magnet.database.engine import create_db_engine
from magnet.database.models import (
    ContextEvent,
    ContextLogRow,
    ExcludedPatternRow,
    ExclusionKind,
    FileEventRow,
    FileEventSource,
    FileEventType,
    FileOriginRow,
    FileRow,
    FileStatus,
    OriginSource,
)

OBSERVATION_TABLES = {"context_log", "files", "file_events", "file_origins", "excluded_patterns"}


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    db = tmp_path / "magnet.db"
    migrate.upgrade(db)
    eng = create_db_engine(db)
    yield eng
    eng.dispose()


def make_file(session: Session, **kw: object) -> FileRow:
    values: dict[str, object] = {
        "original_name": "a.pdf",
        "current_path": r"C:\Users\x\Downloads\a.pdf",
        "first_seen_at": 1_000,
        "last_seen_at": 1_000,
    }
    values.update(kw)
    row = FileRow(**values)
    session.add(row)
    session.flush()
    return row


# ------------------------------------------------------------------ structure


def test_tables_and_columns(engine: Engine) -> None:
    insp = inspect(engine)
    assert set(insp.get_table_names()) >= OBSERVATION_TABLES
    ctx_cols = {c["name"] for c in insp.get_columns("context_log")}
    assert "project_id" not in ctx_cols  # architecture D4
    assert "resolution_confidence" not in ctx_cols
    file_cols = {c["name"] for c in insp.get_columns("files")}
    assert {"in_project_path", "arrived_while_not_running", "public_id"} <= file_cols


def test_spec_indexes_exist(engine: Engine) -> None:
    insp = inspect(engine)
    assert {"ix_context_log_ts"} <= {i["name"] for i in insp.get_indexes("context_log")}
    assert {"ix_files_current_path", "ix_files_first_seen_at"} <= {
        i["name"] for i in insp.get_indexes("files")
    }
    assert {"ix_file_events_file_id_ts"} <= {i["name"] for i in insp.get_indexes("file_events")}


def test_downgrade_to_0001_removes_observation_tables(tmp_path: Path) -> None:
    db = tmp_path / "m.db"
    migrate.upgrade(db)
    assert migrate.downgrade(db, "0001") == "0001"
    eng = create_db_engine(db)
    try:
        names = set(inspect(eng).get_table_names())
    finally:
        eng.dispose()
    assert names.isdisjoint(OBSERVATION_TABLES)
    assert {"settings", "engine_state"} <= names
    assert migrate.upgrade(db) == migrate.head_revision()  # and back up again


# ------------------------------------------------------------------ default exclusions


def test_default_exclusions_present_and_enabled(engine: Engine) -> None:
    with Session(engine) as s:
        rows = s.scalars(select(ExcludedPatternRow)).all()
    assert rows, "default exclusions missing"
    assert all(r.is_default and r.enabled for r in rows)
    processes = {r.pattern for r in rows if r.kind is ExclusionKind.PROCESS}
    titles = {r.pattern for r in rows if r.kind is ExclusionKind.TITLE_REGEX}
    # spec §10: password managers and Windows security prompts
    assert {"keepass.exe", "keepassxc.exe", "1password.exe", "bitwarden.exe"} <= processes
    assert "consent.exe" in processes
    # spec §10 + environment.md: private windows incl. Firefox
    assert {"InPrivate", "Private Browsing"} <= titles


@pytest.mark.parametrize(
    ("title", "excluded"),
    [
        ("Sign in - Google Accounts — Mozilla Firefox", True),
        ("Login | My Bank", True),
        ("Enter your verification code", True),
        ("Your OTP is ready", True),
        ("Reset password - GitHub", True),
        ("Mozilla Firefox Private Browsing", True),
        ("New InPrivate tab - Microsoft Edge", True),
        ("TaskController.java - project - Visual Studio Code", False),
        ("Banner design.psd", False),  # "\bbank" must not hit "banner"
        ("Copy of hotpot recipe", False),  # "\bOTP\b" must not hit "hotpot"
        ("Log in to GitHub · GitHub — Mozilla Firefox", True),
        ("Signin - Microsoft account", True),
        ("Design inspiration - Figma", False),  # not "sign in"
        ("Dialog interface.md - Visual Studio Code", False),  # not "log in"
        ("LoginController.java - project - IntelliJ IDEA", False),  # code about login
    ],
)
def test_default_title_patterns_match_as_intended(
    engine: Engine, title: str, excluded: bool
) -> None:
    with Session(engine) as s:
        patterns = s.scalars(
            select(ExcludedPatternRow.pattern).where(
                ExcludedPatternRow.kind == ExclusionKind.TITLE_REGEX
            )
        ).all()
    hit = any(re.search(p, title, re.IGNORECASE) for p in patterns)
    assert hit is excluded


def test_default_regexes_compile(engine: Engine) -> None:
    with Session(engine) as s:
        for p in s.scalars(
            select(ExcludedPatternRow.pattern).where(
                ExcludedPatternRow.kind == ExclusionKind.TITLE_REGEX
            )
        ):
            re.compile(p)


def test_exclusion_kind_pattern_unique(engine: Engine) -> None:
    with pytest.raises(IntegrityError), Session(engine) as s:
        s.add(ExcludedPatternRow(kind=ExclusionKind.PROCESS, pattern="keepass.exe"))
        s.flush()


# ------------------------------------------------------------------ rows and constraints


def test_round_trip_context_and_file_rows(engine: Engine) -> None:
    with Session(engine) as s:
        s.add(
            ContextLogRow(
                ts=5,
                event=ContextEvent.FOREGROUND,
                process_name="Code.exe",
                window_title="x - Technique Résistances Maroc - Visual Studio Code",
                pid=1234,
                hwnd=0x7FFF_FFFF_FFFF,  # 64-bit handles fit
            )
        )
        s.add(ContextLogRow(ts=6, event=ContextEvent.FOREGROUND, excluded=True))
        f = make_file(s, volume_serial=0xABCD1234, file_id_128=bytes(range(16)))
        s.add(
            FileEventRow(
                file_id=f.id,
                event_type=FileEventType.CREATED,
                new_path=f.current_path,
                ts=1_000,
                source=FileEventSource.WATCHER,
            )
        )
        s.add(FileOriginRow(file_id=f.id, source=OriginSource.ZONE_IDENTIFIER, zone_id=3))
        s.commit()

        rows = s.scalars(select(ContextLogRow).order_by(ContextLogRow.ts)).all()
        assert rows[0].window_title is not None and "Résistances" in rows[0].window_title
        assert rows[0].title_redacted is False and rows[0].idle is False
        assert rows[1].excluded is True and rows[1].window_title is None
        stored = s.scalars(select(FileRow)).one()
        assert stored.status is FileStatus.PRESENT
        assert stored.file_id_128 == bytes(range(16))
        assert len(stored.public_id) >= 20
        assert stored.in_project_path is False


def test_file_identity_unique(engine: Engine) -> None:
    with pytest.raises(IntegrityError), Session(engine) as s:
        make_file(s, volume_serial=1, file_id_128=b"\x01" * 16)
        make_file(s, volume_serial=1, file_id_128=b"\x01" * 16, current_path="other")


def test_files_without_identity_allowed(engine: Engine) -> None:
    """Identity can fail (e.g. access denied); several such files must still be storable."""
    with Session(engine) as s:
        make_file(s)
        make_file(s, current_path="b")
        s.commit()


def test_one_origin_row_per_source(engine: Engine) -> None:
    with pytest.raises(IntegrityError), Session(engine) as s:
        f = make_file(s)
        s.add(FileOriginRow(file_id=f.id, source=OriginSource.ZONE_IDENTIFIER))
        s.add(FileOriginRow(file_id=f.id, source=OriginSource.ZONE_IDENTIFIER))
        s.flush()


def test_file_event_requires_existing_file(engine: Engine) -> None:
    with pytest.raises(IntegrityError), Session(engine) as s:
        s.add(
            FileEventRow(
                file_id=999,
                event_type=FileEventType.CREATED,
                ts=1,
                source=FileEventSource.WATCHER,
            )
        )
        s.flush()


def test_files_with_events_cannot_be_deleted(engine: Engine) -> None:
    """Spec §5.4: never delete a file's record while history points at it."""
    with Session(engine) as s:
        f = make_file(s)
        s.add(
            FileEventRow(
                file_id=f.id, event_type=FileEventType.CREATED, ts=1, source=FileEventSource.WATCHER
            )
        )
        s.commit()
        with pytest.raises(IntegrityError):
            s.execute(text("DELETE FROM files WHERE id = :id"), {"id": f.id})
            s.flush()


def test_invalid_enum_rejected_by_orm(engine: Engine) -> None:
    with pytest.raises(StatementError), Session(engine) as s:
        s.add(ContextLogRow(ts=1, event="bogus"))
        s.flush()


def test_invalid_enum_rejected_by_database(engine: Engine) -> None:
    """CHECK constraint holds even for raw SQL that bypasses the ORM."""
    with pytest.raises(IntegrityError), engine.begin() as conn:
        conn.execute(text("INSERT INTO context_log (ts, event) VALUES (1, 'bogus')"))
