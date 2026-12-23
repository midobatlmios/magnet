"""M6.1: a file that is gone from its path is followed by its ID, or marked missing."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from magnet.collectors.known_folders import WatchedFolder
from magnet.core.observations import FileEventKind, FileObservation
from magnet.database.models import (
    FileEventRow,
    FileEventSource,
    FileEventType,
    FileRow,
    FileSearchRow,
    FileStatus,
    ProjectPathRow,
    ProjectRow,
)
from magnet.database.repositories import files as repo
from magnet.database.write_queue import WriteQueue
from magnet.engine.pipeline import FilePipeline
from magnet.engine.reconcile import Gone, Reconciler
from magnet.files.identity import get_identity, path_of, real_path
from magnet.privacy.exclusions import ExclusionRule, ExclusionSet
from magnet.privacy.redaction import PrivacyFilter

HOME = r"C:\U"
DESKTOP, DOWNLOADS, ATLAS = rf"{HOME}\Desktop", rf"{HOME}\Downloads", rf"{HOME}\work\atlas"
OLD = rf"{DOWNLOADS}\plan.pdf"
W, R = FileEventSource.WATCHER, FileEventSource.RECONCILE
SERIAL, T0 = (1 << 64) - 7, 1_800_000_000_000  # a serial that is negative in SQLite


def number(n: int) -> bytes:
    return n.to_bytes(16, "little")


class Volume:
    """Stand-in for Windows: where the file with an ID is now."""

    def __init__(self) -> None:
        self.at: dict[bytes, str] = {}
        self.links: dict[str, str] = {}  # junction -> the folder it leads to

    def locate(self, serial: int, file_id: bytes, near: str) -> str | None:
        assert serial == SERIAL and near  # unsigned again, as Windows gives it
        return self.at.get(file_id)

    def real(self, path: str) -> str | None:
        return self.links.get(path, path)


@pytest.fixture
def volume() -> Volume:
    return Volume()


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    """With one registered project, in a folder that is not watched."""
    with Session(engine) as s, s.begin():
        project = ProjectRow(name="Atlas", created_at=1, updated_at=1)
        s.add(project)
        s.flush()
        s.add(ProjectPathRow(project_id=project.id, path=ATLAS))
        s.flush()
        yield s


def make(volume: Volume, *rules: tuple[str, str]) -> Reconciler:
    privacy = PrivacyFilter(ExclusionSet.from_rules(ExclusionRule(k, v) for k, v in rules))
    return Reconciler([DESKTOP, DOWNLOADS], privacy, locate=volume.locate, real=volume.real)


def record(s: Session, path: str = OLD, n: int | None = 1, ts: int = T0) -> int:
    facts = repo.FileFacts(
        path=path,
        ts=ts,
        size=10,
        fs_modified_at=ts,
        volume_serial=None if n is None else SERIAL - (1 << 64),
        file_id_128=None if n is None else number(n),
    )
    return repo.record_present(s, facts, FileEventType.CREATED, W)


def state(s: Session, file_id: int) -> tuple[str, FileStatus]:
    row = s.get_one(FileRow, file_id)
    return row.current_path, row.status


def last_event(s: Session, file_id: int) -> tuple[object, ...]:
    query = select(FileEventRow).where(FileEventRow.file_id == file_id)
    e = s.scalars(query.order_by(FileEventRow.id.desc())).first()
    assert e is not None
    return e.event_type, e.old_path, e.new_path, e.source, e.ts


@pytest.mark.parametrize(
    "new",
    [
        rf"{DOWNLOADS}\plan-final.pdf",  # renamed
        rf"{DESKTOP}\Études\plan.pdf",  # another watched folder
        rf"{ATLAS}\docs\plan.pdf",  # a project folder that is not watched
    ],
)
def test_a_file_in_a_followed_place_keeps_its_record(
    session: Session, volume: Volume, new: str
) -> None:
    a = record(session)
    before = session.get_one(FileRow, a).public_id
    volume.at[number(1)] = new
    assert make(volume).gone(session, OLD, T0 + 5, W) == Gone(True, (a,))
    assert state(session, a) == (new, FileStatus.PRESENT)
    assert last_event(session, a) == (FileEventType.MOVED, OLD, new, R, T0 + 5)
    row = session.get_one(FileRow, a)
    assert (row.public_id, row.original_name, row.path_key) == (before, "plan.pdf", new.casefold())


@pytest.mark.parametrize(
    "new",
    [
        None,  # really deleted
        r"C:\$Recycle.Bin\S-1-5-21\$R1X2Y3.pdf",
        rf"{HOME}\Documents\plan.pdf",  # nobody asked Magnet to look there
        rf"{HOME}\work\atlas-old\plan.pdf",  # only begins like the project's folder
        rf"{DESKTOP}\app\node_modules\plan.pdf",
        rf"{ATLAS}\dist\plan.pdf",
        rf"{DESKTOP}\plan.pdf.tmp",
        rf"{DESKTOP}\Private\plan.pdf",  # excluded
        rf"{ATLAS}\secret\plan.pdf",  # excluded
    ],
)
def test_anywhere_else_it_is_missing_and_the_place_is_not_stored(
    engine: Engine, session: Session, volume: Volume, new: str | None
) -> None:
    a = record(session)
    if new is not None:
        volume.at[number(1)] = new
    rules = (("path", rf"{DESKTOP}\Private"), ("path", rf"{ATLAS}\secret"))
    assert make(volume, *rules).gone(session, OLD, T0 + 5, W) == Gone(True, missing=1)
    assert state(session, a) == (OLD, FileStatus.MISSING)
    assert last_event(session, a) == (FileEventType.DELETED, OLD, None, W, T0 + 5)


def test_a_watched_folder_decides_for_a_project_inside_it(session: Session, volume: Volume) -> None:
    """The watcher and the scans never look into this one, so nobody could follow the file."""
    skipped = rf"{DESKTOP}\site\dist"
    session.add(ProjectPathRow(project_id=1, path=skipped))
    a = record(session)
    volume.at[number(1)] = rf"{skipped}\plan.pdf"
    assert make(volume).gone(session, OLD, T0 + 5, W) == Gone(True, missing=1)
    assert state(session, a) == (OLD, FileStatus.MISSING)


def test_a_file_without_identity_is_missing(session: Session, volume: Volume) -> None:
    a = record(session, n=None)
    assert make(volume).gone(session, OLD, T0 + 5, W) == Gone(True, missing=1)
    assert state(session, a) == (OLD, FileStatus.MISSING)


def test_an_unknown_path_changes_nothing(session: Session, volume: Volume) -> None:
    assert make(volume).gone(session, OLD, T0, W) == Gone(False)
    assert session.scalars(select(FileEventRow)).all() == []


def test_still_there_changes_nothing(session: Session, volume: Volume) -> None:
    a = record(session)
    volume.at[number(1)] = OLD.upper()
    assert make(volume).gone(session, OLD, T0 + 5, W) == Gone(True)
    assert state(session, a) == (OLD, FileStatus.PRESENT)
    assert last_event(session, a)[0] is FileEventType.CREATED


def test_renamed_over_another_file_only_the_replaced_one_is_missing(
    session: Session, volume: Volume
) -> None:
    """The report for the replaced file comes last, when both records have this path."""
    replaced = record(session, rf"{DESKTOP}\b.txt", n=2)
    renamed = record(session, rf"{DESKTOP}\a.txt", n=1, ts=T0 + 1)
    moved = repo.FileFacts(rf"{DESKTOP}\b.txt", T0 + 2)
    repo.record_moved(session, rf"{DESKTOP}\a.txt", moved, W)
    volume.at[number(1)] = rf"{DESKTOP}\b.txt"
    assert make(volume).gone(session, rf"{DESKTOP}\b.txt", T0 + 2, W) == Gone(True, missing=1)
    assert state(session, renamed) == (rf"{DESKTOP}\b.txt", FileStatus.PRESENT)
    assert state(session, replaced) == (rf"{DESKTOP}\b.txt", FileStatus.MISSING)


def test_a_folder_reached_through_a_junction_keeps_its_own_name(
    session: Session, volume: Volume
) -> None:
    a = record(session)
    volume.links[ATLAS] = r"D:\Data\atlas"
    volume.at[number(1)] = r"D:\Data\atlas\docs\plan.pdf"
    assert make(volume).gone(session, OLD, T0 + 5, W) == Gone(True, (a,))
    assert state(session, a) == (rf"{ATLAS}\docs\plan.pdf", FileStatus.PRESENT)


def test_missing_files_are_looked_for_again(engine: Engine, volume: Volume) -> None:
    """Only where Magnet follows files, and without changing anything itself."""
    with Session(engine) as s, s.begin():
        for n, name in enumerate(("back.pdf", "binned.pdf", "deleted.pdf", "here.pdf"), start=1):
            record(s, rf"{DOWNLOADS}\{name}", n)
            if name != "here.pdf":
                repo.record_deleted(s, rf"{DOWNLOADS}\{name}", T0, W)
        record(s, rf"{DOWNLOADS}\no-id.pdf", None)
        repo.record_deleted(s, rf"{DOWNLOADS}\no-id.pdf", T0, W)
    back = rf"{ATLAS}\docs\back.pdf"
    volume.at = {
        number(1): back,
        number(2): r"C:\$Recycle.Bin\S-1\$R1.pdf",
        number(4): rf"{DESKTOP}\here.pdf",
    }
    assert make(volume).found_again(engine) == []  # no project has this folder yet
    with Session(engine) as s, s.begin():
        project = ProjectRow(name="Atlas", created_at=1, updated_at=1)
        s.add(project)
        s.flush()
        s.add(ProjectPathRow(project_id=project.id, path=ATLAS))
    assert make(volume).found_again(engine) == [back]


# ------------------------------------------------------------------ in the pipeline


def test_a_removed_folder_is_looked_at_again(engine: Engine, volume: Volume) -> None:
    """Windows names only the folder. The files in it are found gone by a rescan."""
    with Session(engine) as s, s.begin():
        record(s, rf"{DOWNLOADS}\old\deep\a.txt")
        record(s, rf"{DOWNLOADS}\older.txt", n=2)
    asked: list[str] = []
    queue = WriteQueue(engine).start()
    try:
        privacy = PrivacyFilter(ExclusionSet.from_rules(()))
        pipe = FilePipeline(queue, privacy, [], locate=volume.locate, rescan=asked.append)
        for name in ("old", "older.txt", "never-seen", "ol"):
            path = rf"{DOWNLOADS}\{name}"
            pipe.handle(FileObservation(T0 + 5, FileEventKind.DELETED, path, DOWNLOADS))
        queue.call(lambda _s: None)
    finally:
        queue.stop()
    assert asked == [rf"{DOWNLOADS}\old"]
    assert (pipe.stats.deleted, pipe.stats.followed) == (1, 0)


def test_the_pipeline_follows_a_file_and_search_knows_its_new_name(
    engine: Engine, volume: Volume
) -> None:
    with Session(engine) as s, s.begin():
        a = record(s)
        b = record(s, rf"{DOWNLOADS}\old.txt", n=2)
    folder = WatchedFolder("desktop", Path(DESKTOP), "known", True)
    volume.at[number(1)] = rf"{DESKTOP}\blueprint.pdf"
    queue = WriteQueue(engine).start()
    try:
        privacy = PrivacyFilter(ExclusionSet.from_rules(()))
        pipe = FilePipeline(queue, privacy, [folder], locate=volume.locate)
        for path in (OLD, rf"{DOWNLOADS}\old.txt"):
            pipe.handle(FileObservation(T0 + 5, FileEventKind.DELETED, path, DOWNLOADS))
        queue.call(lambda _s: None)
    finally:
        queue.stop()
    assert (pipe.stats.followed, pipe.stats.deleted, pipe.stats.index_errors) == (1, 1, 0)
    with Session(engine) as s:
        assert state(s, a) == (rf"{DESKTOP}\blueprint.pdf", FileStatus.PRESENT)
        assert state(s, b) == (rf"{DOWNLOADS}\old.txt", FileStatus.MISSING)
        assert "blueprint" in s.get_one(FileSearchRow, a).names


# ------------------------------------------------------------------ with Windows itself


@pytest.fixture
def place(tmp_path: Path) -> Callable[[str], Path]:
    def make_path(name: str) -> Path:
        path = tmp_path / "disk" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    return make_path


@pytest.mark.windows
def test_windows_finds_a_file_by_its_id(place: Callable[[str], Path]) -> None:
    old, new = place("a/plan.txt"), place("Études 2026/deep/Plan Ÿ 日本.txt")
    old.write_text("x", encoding="utf-8")
    ident = get_identity(str(old))
    assert ident is not None

    def now() -> str | None:
        return path_of(ident.volume_serial, ident.file_id, str(old))

    assert now() == real_path(str(old))
    old.rename(new)
    old.parent.rmdir()  # where it was does not have to exist any more
    assert now() == real_path(str(new))
    assert path_of(ident.volume_serial ^ 1, ident.file_id, str(old)) is None  # another volume
    new.write_text("changed", encoding="utf-8")
    assert now() == real_path(str(new))
    new.unlink()
    assert now() is None
    new.write_text("another file with the same name", encoding="utf-8")
    assert now() is None


@pytest.mark.windows
def test_windows_says_where_a_junction_leads(place: Callable[[str], Path]) -> None:
    target, link = place("target/x").parent, place("link")
    import _winapi

    _winapi.CreateJunction(str(target), str(link))
    assert real_path(str(link)) == real_path(str(target)) != str(link)
    assert real_path(str(link / "gone")) is None


@pytest.mark.windows
def test_no_drive_no_answer() -> None:
    assert path_of(1, bytes(16), r"?:\nowhere\x.txt") is None
