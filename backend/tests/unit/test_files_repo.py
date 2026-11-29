"""M1.21: file records — identity first, path second, never deleted, one origin per source."""

from __future__ import annotations

from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from magnet.database.models import (
    FileEventRow,
    FileEventSource,
    FileEventType,
    FileOriginRow,
    FileRow,
    FileStatus,
    OriginSource,
)
from magnet.database.repositories import files as repo

W = FileEventSource.WATCHER
ID_A = (123, b"\x01" * 16)


def facts(
    path: str, ts: int = 1_000, ident: tuple[int, bytes] | None = ID_A, **kw: object
) -> repo.FileFacts:
    serial, fid = ident if ident else (None, None)
    return repo.FileFacts(path=path, ts=ts, size=10, volume_serial=serial, file_id_128=fid, **kw)  # type: ignore[arg-type]


def events(s: Session, file_id: int) -> list[tuple[FileEventType, str | None, str | None]]:
    return [
        (e.event_type, e.old_path, e.new_path)
        for e in s.scalars(
            select(FileEventRow).where(FileEventRow.file_id == file_id).order_by(FileEventRow.id)
        )
    ]


def test_create_then_modify_same_record(engine: Engine) -> None:
    with Session(engine) as s, s.begin():
        a = repo.record_present(s, facts(r"C:\D\a.pdf"), FileEventType.CREATED, W)
        b = repo.record_present(s, facts(r"C:\D\a.pdf", ts=2_000), FileEventType.MODIFIED, W)
        assert a == b
        row = s.get(FileRow, a)
        assert row is not None and row.first_seen_at == 1_000 and row.last_seen_at == 2_000
        assert row.path_key == r"c:\d\a.pdf"
        assert [k for k, _, _ in events(s, a)] == [FileEventType.CREATED, FileEventType.MODIFIED]


def test_identity_follows_a_move_seen_as_new_file(engine: Engine) -> None:
    """Moved while Magnet wasn't looking: same identity at a new path = same record, a move."""
    with Session(engine) as s, s.begin():
        a = repo.record_present(s, facts(r"C:\D\draft.docx"), FileEventType.CREATED, W)
        b = repo.record_present(
            s, facts(r"C:\D\Client\final.docx", ts=5_000), FileEventType.CREATED, W
        )
        assert a == b
        assert events(s, a)[-1] == (
            FileEventType.MOVED,
            r"C:\D\draft.docx",
            r"C:\D\Client\final.docx",
        )
        assert s.scalar(select(func.count()).select_from(FileRow)) == 1


def test_path_match_is_unicode_case_insensitive(engine: Engine) -> None:
    """SQLite's lower() would miss this: 'É' vs 'é'."""
    with Session(engine) as s, s.begin():
        a = repo.record_present(
            s, facts(r"C:\D\ÉCOLE\Plan.PDF", ident=None), FileEventType.CREATED, W
        )
        b = repo.record_present(
            s, facts(r"c:\d\école\plan.pdf", ident=None), FileEventType.MODIFIED, W
        )
        assert a == b


def test_replace_save_takes_the_new_identity(engine: Engine) -> None:
    with Session(engine) as s, s.begin():
        a = repo.record_present(s, facts(r"C:\D\letter.docx"), FileEventType.CREATED, W)
        b = repo.record_present(
            s, facts(r"C:\D\letter.docx", ident=(123, b"\x02" * 16)), FileEventType.MODIFIED, W
        )
        assert a == b
        row = s.get(FileRow, a)
        assert row is not None and row.file_id_128 == b"\x02" * 16


def test_delete_marks_missing_never_removes(engine: Engine) -> None:
    with Session(engine) as s, s.begin():
        a = repo.record_present(s, facts(r"C:\D\a.png"), FileEventType.CREATED, W)
        assert repo.record_deleted(s, r"C:\D\A.PNG", 9_000, W) == a
        row = s.get(FileRow, a)
        assert row is not None and row.status is FileStatus.MISSING
        assert repo.record_deleted(s, r"C:\D\a.png", 9_500, W) is None  # already missing
        assert repo.record_deleted(s, r"C:\D\never-seen.txt", 9_500, W) is None


def test_deleted_then_back_reuses_the_record(engine: Engine) -> None:
    with Session(engine) as s, s.begin():
        a = repo.record_present(s, facts(r"C:\D\a.png"), FileEventType.CREATED, W)
        repo.record_deleted(s, r"C:\D\a.png", 2_000, W)
        b = repo.record_present(s, facts(r"C:\D\a.png", ts=3_000), FileEventType.CREATED, W)
        assert a == b
        row = s.get(FileRow, a)
        assert row is not None and row.status is FileStatus.PRESENT


def test_record_moved(engine: Engine) -> None:
    with Session(engine) as s, s.begin():
        a = repo.record_present(s, facts(r"C:\D\a.txt", ident=None), FileEventType.CREATED, W)
        b = repo.record_moved(s, r"C:\D\a.txt", facts(r"C:\D\b.txt", ts=2_000, ident=None), W)
        assert a == b
        row = s.get(FileRow, a)
        assert (
            row is not None and row.current_path == r"C:\D\b.txt" and row.path_key == r"c:\d\b.txt"
        )
        c = repo.record_moved(s, r"C:\D\unknown.txt", facts(r"C:\D\c.txt", ident=None), W)
        assert c != a  # unknown source path: recorded as a new file


def test_one_origin_row_per_source_refreshed(engine: Engine) -> None:
    z1 = repo.OriginData(OriginSource.ZONE_IDENTIFIER, zone_id=3, host_url="https://a.test/x")
    z2 = repo.OriginData(OriginSource.ZONE_IDENTIFIER, zone_id=3, host_url="https://b.test/y")
    shot = repo.OriginData(
        OriginSource.SCREENSHOT, raw={"process_name": "Code.exe", "window_title": "é"}
    )
    with Session(engine) as s, s.begin():
        a = repo.record_present(
            s, facts(r"C:\D\x.zip", origins=(z1, shot)), FileEventType.CREATED, W
        )
        repo.record_present(s, facts(r"C:\D\x.zip", origins=(z2,)), FileEventType.MODIFIED, W)
        rows = s.scalars(select(FileOriginRow).where(FileOriginRow.file_id == a)).all()
        by_source = {r.source: r for r in rows}
        assert len(rows) == 2
        assert by_source[OriginSource.ZONE_IDENTIFIER].host_url == "https://b.test/y"
        raw = by_source[OriginSource.SCREENSHOT].raw_json
        assert raw is not None and '"window_title": "é"' in raw


def test_flags_stored(engine: Engine) -> None:
    with Session(engine) as s, s.begin():
        a = repo.record_present(
            s, facts(r"C:\D\old.pdf", baseline=True), FileEventType.CREATED, FileEventSource.STARTUP
        )
        b = repo.record_present(
            s,
            facts(r"C:\D\new.pdf", ident=(1, b"\x09" * 16), arrived_while_not_running=True),
            FileEventType.CREATED,
            FileEventSource.STARTUP,
        )
        ra, rb = s.get(FileRow, a), s.get(FileRow, b)
        assert ra is not None and ra.baseline and not ra.arrived_while_not_running
        assert rb is not None and rb.arrived_while_not_running and not rb.baseline


def test_present_under(engine: Engine) -> None:
    with Session(engine) as s, s.begin():
        repo.record_present(
            s, facts(r"C:\U\Desktop\a.txt", ident=None, fs_modified_at=5), FileEventType.CREATED, W
        )
        repo.record_present(
            s, facts(r"C:\U\Desktop\Sub\ÉTÉ.png", ident=None), FileEventType.CREATED, W
        )
        repo.record_present(
            s, facts(r"C:\U\DesktopOld\x.txt", ident=None), FileEventType.CREATED, W
        )
        gone = repo.record_present(
            s, facts(r"C:\U\Desktop\gone.txt", ident=None), FileEventType.CREATED, W
        )
        repo.record_deleted(s, r"C:\U\Desktop\gone.txt", 2, W)
        found = repo.present_under(s, r"c:\u\desktop")
        assert sorted(found) == [r"C:\U\Desktop\Sub\ÉTÉ.png", r"C:\U\Desktop\a.txt"]
        assert found[r"C:\U\Desktop\a.txt"] == (10, 5_000_000)
        assert gone > 0


def test_repeat_report_without_change_adds_no_event(engine: Engine) -> None:
    """M1.25: a rescan reporting a file already recorded unchanged is not a new event."""
    f = facts(r"C:\D.pdf", fs_modified_at=500)
    with Session(engine) as s, s.begin():
        a = repo.record_present(s, f, FileEventType.CREATED, FileEventSource.STARTUP)
        b = repo.record_present(
            s, facts(r"C:\D.pdf", ts=9_000, fs_modified_at=500),
            FileEventType.CREATED, FileEventSource.RESCAN,
        )  # fmt: skip
        assert a == b and len(events(s, a)) == 1
        row = s.get(FileRow, a)
        assert row is not None and row.last_seen_at == 9_000
        # a real change still counts
        repo.record_present(
            s, facts(r"C:\D.pdf", ts=9_500, fs_modified_at=600),
            FileEventType.MODIFIED, FileEventSource.WATCHER,
        )  # fmt: skip
        assert [k for k, _, _ in events(s, a)] == [FileEventType.CREATED, FileEventType.MODIFIED]
