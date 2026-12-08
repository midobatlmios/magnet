"""M1.21: every branch of the file pipeline, with stand-in readers and a real write queue."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from magnet.core.clock import FakeClock
from magnet.core.observations import (
    ContextEvent,
    FileEventKind,
    FileObservation,
    OriginSource,
    WindowObservation,
)
from magnet.database.models import FileEventRow, FileEventType, FileOriginRow, FileRow, FileStatus
from magnet.database.write_queue import WriteQueue
from magnet.engine.pipeline import FilePipeline
from magnet.files.filetypes import classify
from magnet.files.identity import FileIdentity
from magnet.files.metadata import FileMetadata
from magnet.origin.exif import ExifInfo
from magnet.origin.screenshot import ForegroundHistory
from magnet.origin.zone_identifier import ZoneInfo
from magnet.privacy.exclusions import ExclusionRule, ExclusionSet
from magnet.privacy.pause import PauseControl
from magnet.privacy.redaction import PrivacyFilter

ROOT = r"C:\U\Downloads"
T0 = 1_800_000_000_000


def p(name: str) -> str:
    return rf"{ROOT}\{name}"


class Disk:
    """Stand-in for identity / metadata / zone / exif readers."""

    def __init__(self) -> None:
        self.files: dict[str, int] = {}  # path -> file number
        self.placeholders: set[str] = set()
        self.zone_reads = 0

    def identity(self, path: str) -> FileIdentity | None:
        n = self.files.get(path)
        return FileIdentity(7, n.to_bytes(16, "little"), "file_id_info") if n else None

    def metadata(self, path: str) -> FileMetadata | None:
        if path not in self.files:
            return None
        return FileMetadata(
            size=100,
            created_ms=T0,
            modified_ms=T0,
            type=classify(Path(path).suffix, None),
            placeholder=path in self.placeholders,
            attributes=0,
        )

    def zone(self, path: str) -> ZoneInfo | None:
        self.zone_reads += 1
        return ZoneInfo(3, "https://dl.test/x", None, {"zoneid": "3"})

    def exif(self, path: str) -> ExifInfo | None:
        return ExifInfo(T0 - 86_400_000, "2026:11:27 10:00:00", True, "Canon", "EOS R6", None)


@pytest.fixture
def disk() -> Disk:
    return Disk()


@pytest.fixture
def queue(engine: Engine) -> Iterator[WriteQueue]:
    q = WriteQueue(engine).start()
    yield q
    q.stop()


def make(
    queue: WriteQueue,
    disk: Disk,
    rules: tuple[tuple[str, str], ...] = (),
    pause: PauseControl | None = None,
    history: ForegroundHistory | None = None,
) -> FilePipeline:
    privacy = PrivacyFilter(ExclusionSet.from_rules(ExclusionRule(k, v) for k, v in rules))
    return FilePipeline(
        queue,
        privacy,
        [],
        pause=pause,
        history=history,
        identity=disk.identity,
        metadata=disk.metadata,
        zone=disk.zone,
        exif=disk.exif,
    )


def ob(kind: FileEventKind, name: str, dest: str | None = None, **kw: object) -> FileObservation:
    return FileObservation(T0, kind, p(name), ROOT, dest_path=p(dest) if dest else None, **kw)  # type: ignore[arg-type]


def run(pipe: FilePipeline, obs: FileObservation, queue: WriteQueue) -> None:
    pipe.handle(obs)
    queue.call(lambda _s: None)  # wait until written


def rows(engine: Engine) -> list[tuple[str, FileStatus]]:
    with Session(engine) as s:
        return [(r.current_path, r.status) for r in s.scalars(select(FileRow).order_by(FileRow.id))]


def test_created_with_zone_and_download_start(
    engine: Engine, queue: WriteQueue, disk: Disk
) -> None:
    disk.files[p("a.zip")] = 1
    pipe = make(queue, disk)
    run(pipe, ob(FileEventKind.CREATED, "a.zip", temp_path=p("a.zip.part")), queue)
    with Session(engine) as s:
        origin = s.scalars(select(FileOriginRow)).one()
        assert origin.download_started_at == T0 and origin.host_url == "https://dl.test/x"
    assert pipe.stats.recorded == 1


def test_saving_a_screenshot_again_keeps_the_captured_window(
    engine: Engine, queue: WriteQueue, disk: Disk
) -> None:
    name = "Screenshot 2026-12-03 193452.png"
    disk.files[p(name)] = 1
    history = ForegroundHistory()
    pipe = make(queue, disk, history=history)
    for kind, title in (
        (FileEventKind.CREATED, "My site"),
        (FileEventKind.MODIFIED, "Save As"),
    ):
        history.add(WindowObservation(T0, ContextEvent.FOREGROUND, "x.exe", window_title=title))
        run(pipe, ob(kind, name), queue)
    with Session(engine) as s:
        shot = select(FileOriginRow).where(FileOriginRow.source == OriginSource.SCREENSHOT)
        raw = s.scalars(shot).one().raw_json
    assert raw is not None and "My site" in raw and "Save As" not in raw


def test_image_gets_exif_capture_time(engine: Engine, queue: WriteQueue, disk: Disk) -> None:
    disk.files[p("IMG_1.jpg")] = 2
    run(make(queue, disk), ob(FileEventKind.CREATED, "IMG_1.jpg"), queue)
    with Session(engine) as s:
        assert s.scalars(select(FileRow)).one().exif_capture_at == T0 - 86_400_000


def test_onedrive_placeholder_origins_not_read(
    engine: Engine, queue: WriteQueue, disk: Disk
) -> None:
    disk.files[p("cloud.pdf")] = 3
    disk.placeholders.add(p("cloud.pdf"))
    run(make(queue, disk), ob(FileEventKind.CREATED, "cloud.pdf"), queue)
    assert disk.zone_reads == 0
    assert rows(engine) == [(p("cloud.pdf"), FileStatus.PRESENT)]


def test_deleted_and_moved(engine: Engine, queue: WriteQueue, disk: Disk) -> None:
    disk.files[p("a.txt")] = 4
    pipe = make(queue, disk)
    run(pipe, ob(FileEventKind.CREATED, "a.txt"), queue)
    disk.files[p("b.txt")] = disk.files.pop(p("a.txt"))
    run(pipe, ob(FileEventKind.MOVED, "a.txt", "b.txt"), queue)
    assert rows(engine) == [(p("b.txt"), FileStatus.PRESENT)]
    del disk.files[p("b.txt")]
    run(pipe, ob(FileEventKind.DELETED, "b.txt"), queue)
    assert rows(engine) == [(p("b.txt"), FileStatus.MISSING)]
    with Session(engine) as s:
        kinds = [e.event_type for e in s.scalars(select(FileEventRow).order_by(FileEventRow.id))]
    assert kinds == [FileEventType.CREATED, FileEventType.MOVED, FileEventType.DELETED]
    assert (pipe.stats.moved, pipe.stats.deleted) == (1, 1)


def test_moved_into_excluded_folder_counts_as_deleted(
    engine: Engine, queue: WriteQueue, disk: Disk
) -> None:
    disk.files[p("tax.pdf")] = 5
    pipe = make(queue, disk, rules=(("path", rf"{ROOT}\Private"),))
    run(pipe, ob(FileEventKind.CREATED, "tax.pdf"), queue)
    disk.files[p(r"Private\tax.pdf")] = disk.files.pop(p("tax.pdf"))
    run(pipe, ob(FileEventKind.MOVED, "tax.pdf", r"Private\tax.pdf"), queue)
    assert rows(engine) == [(p("tax.pdf"), FileStatus.MISSING)]  # new location never stored


def test_excluded_paths_never_recorded(engine: Engine, queue: WriteQueue, disk: Disk) -> None:
    disk.files[p("vault.kdbx")] = 6
    pipe = make(queue, disk, rules=(("extension", ".kdbx"),))
    run(pipe, ob(FileEventKind.CREATED, "vault.kdbx"), queue)
    run(pipe, ob(FileEventKind.DELETED, "vault.kdbx"), queue)
    run(pipe, ob(FileEventKind.MOVED, r"x.kdbx", "y.kdbx"), queue)
    assert rows(engine) == [] and pipe.stats.excluded == 3


def test_paused_records_nothing(
    engine: Engine, queue: WriteQueue, disk: Disk, tmp_path: Path
) -> None:
    disk.files[p("a.txt")] = 7
    pause = PauseControl(tmp_path, FakeClock(T0))
    pause.pause()
    pipe = make(queue, disk, pause=pause)
    run(pipe, ob(FileEventKind.CREATED, "a.txt"), queue)
    assert rows(engine) == [] and pipe.stats.paused == 1


def test_vanished_burst_and_errors(engine: Engine, queue: WriteQueue, disk: Disk) -> None:
    pipe = make(queue, disk)
    run(pipe, ob(FileEventKind.CREATED, "gone.txt"), queue)  # not on "disk"
    run(pipe, FileObservation(T0, FileEventKind.BURST, p("unzipped"), ROOT, count=900), queue)

    def broken(_path: str) -> FileMetadata | None:
        raise RuntimeError("disk error")

    disk.files[p("x.txt")] = 8
    pipe_err = FilePipeline(queue, PrivacyFilter(ExclusionSet()), [], metadata=broken)
    assert pipe_err.handle(ob(FileEventKind.CREATED, "x.txt")) is None  # never raises
    assert rows(engine) == []
    assert (pipe.stats.vanished, pipe.stats.bursts, pipe_err.stats.errors) == (1, 1, 1)


def test_startup_and_baseline_sources(engine: Engine, queue: WriteQueue, disk: Disk) -> None:
    disk.files[p("old.pdf")] = 9
    disk.files[p("new.pdf")] = 10
    pipe = make(queue, disk)
    run(pipe, ob(FileEventKind.CREATED, "old.pdf", source="baseline"), queue)
    run(pipe, ob(FileEventKind.CREATED, "new.pdf", source="startup"), queue)
    with Session(engine) as s:
        old = s.scalars(select(FileRow).where(FileRow.original_name == "old.pdf")).one()
        new = s.scalars(select(FileRow).where(FileRow.original_name == "new.pdf")).one()
    assert old.baseline and not old.arrived_while_not_running
    assert new.arrived_while_not_running and not new.baseline
