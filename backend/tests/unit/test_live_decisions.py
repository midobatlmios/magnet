"""M3.11b: each new file is decided and stored with it, in one transaction."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import PureWindowsPath

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from magnet.attribution import AttributionSettings, Family, Outcome
from magnet.attribution.decision import MagnetEngine
from magnet.core.clock import FakeClock
from magnet.core.observations import ContextEvent, FileEventKind, FileObservation
from magnet.database.models import AttributionRow, ContextLogRow, FileRow
from magnet.database.write_queue import WriteQueue
from magnet.engine.decisions import LiveAttribution, load
from magnet.engine.focus import choose
from magnet.engine.pipeline import FilePipeline
from magnet.evaluation.replay import cases, replay
from magnet.files.filetypes import classify
from magnet.files.identity import FileIdentity
from magnet.files.metadata import FileMetadata
from magnet.privacy.exclusions import ExclusionSet
from magnet.privacy.redaction import PrivacyFilter
from magnet.projects import registry
from magnet.projects.registry import ProjectChange

DOWNLOADS = r"C:\Users\sam\Downloads"
ATLAS = r"C:\Users\sam\Desktop\atlas-web"
T0 = 1_800_000_000_000
IDLE = 5 * 60_000
TITLE = "app.py - atlas-web - Visual Studio Code"


class Disk:
    """Stand-in for the identity and metadata readers: files that exist, by number."""

    def __init__(self) -> None:
        self.files: dict[str, int] = {}

    def identity(self, path: str) -> FileIdentity | None:
        n = self.files.get(path)
        return FileIdentity(7, n.to_bytes(16, "little"), "file_id_info") if n else None

    def metadata(self, path: str) -> FileMetadata | None:
        if path not in self.files:
            return None
        return FileMetadata(
            size=1,
            created_ms=T0,
            modified_ms=T0,
            type=classify(PureWindowsPath(path).suffix, None),
            placeholder=False,
            attributes=0,
        )


@pytest.fixture
def queue(engine: Engine) -> Iterator[WriteQueue]:
    q = WriteQueue(engine).start()
    yield q
    q.stop()


def setup(engine: Engine) -> int:
    with Session(engine) as s, s.begin():
        pid = registry.add(s, ProjectChange(name="Atlas", add_paths=[(ATLAS, None)]), 1)
        s.add(
            ContextLogRow(
                ts=T0 - 10_000,
                event=ContextEvent.FOREGROUND,
                process_name="Code.exe",
                window_title=TITLE,
            )
        )
    return pid


def pipeline(queue: WriteQueue, disk: Disk, attribute: object) -> FilePipeline:
    return FilePipeline(
        queue,
        PrivacyFilter(ExclusionSet()),
        [],
        identity=disk.identity,
        metadata=disk.metadata,
        zone=lambda _p: None,
        exif=lambda _p: None,
        attribute=attribute,  # type: ignore[arg-type]
    )


def arrive(
    pipe: FilePipeline,
    queue: WriteQueue,
    path: str,
    kind: FileEventKind = FileEventKind.CREATED,
    source: str = "watcher",
    ts: int = T0,
) -> None:
    pipe.handle(FileObservation(ts, kind, path, DOWNLOADS, source=source))
    queue.call(lambda _s: None)


def decisions(engine: Engine) -> list[tuple[str, str, int | None]]:
    with Session(engine) as s:
        return [
            (s.get_one(FileRow, r.file_id).original_name, r.outcome.value, r.project_id)
            for r in s.scalars(select(AttributionRow).order_by(AttributionRow.id))
        ]


def test_the_window_in_front_gives_a_guess_and_decides_with_the_focus(
    engine: Engine, queue: WriteQueue
) -> None:
    pid = setup(engine)
    disk = Disk()
    disk.files[DOWNLOADS + r"\data.json"] = 1
    live = LiveAttribution(IDLE, FakeClock(T0 + 5_000))
    pipe = pipeline(queue, disk, live)
    arrive(pipe, queue, DOWNLOADS + r"\data.json")
    assert decisions(engine) == [("data.json", "unsure", None)]
    assert live.decided == 1
    with Session(engine) as s:
        row = s.scalars(select(AttributionRow)).one()
        assert row.decided_at == T0 + 5_000 and row.has_titles
        assert row.engine_version == MagnetEngine.version
        assert [c.project_id for c in load(row).candidates] == [pid]
    queue.call(lambda s: choose(s, pid, T0 - 5_000))
    disk.files[DOWNLOADS + r"\more.json"] = 2
    arrive(pipe, queue, DOWNLOADS + r"\more.json")
    assert decisions(engine)[1:] == [("more.json", "auto", pid)]


def test_the_users_own_limits_count_for_the_next_file(engine: Engine, queue: WriteQueue) -> None:
    pid = setup(engine)
    queue.call(lambda s: choose(s, pid, T0 - 5_000))
    disk = Disk()
    live = LiveAttribution(IDLE, FakeClock(T0))
    pipe = pipeline(queue, disk, live)
    for number, (name, limits) in enumerate(
        (("a.json", live.settings), ("b.json", AttributionSettings(auto_min_score=0.999))), 1
    ):
        disk.files[DOWNLOADS + "\\" + name] = number
        live.settings = limits
        arrive(pipe, queue, DOWNLOADS + "\\" + name)
    assert [(n, o) for n, o, _ in decisions(engine)] == [("a.json", "auto"), ("b.json", "unsure")]


def test_replay_gives_the_same_decision(engine: Engine, queue: WriteQueue) -> None:
    setup(engine)
    disk = Disk()
    disk.files[DOWNLOADS + r"\data.json"] = 1
    arrive(
        pipeline(queue, disk, LiveAttribution(IDLE, FakeClock(T0))),
        queue,
        DOWNLOADS + r"\data.json",
    )
    with Session(engine) as s:
        f = s.scalars(select(FileRow)).one()
        stored = load(s.scalars(select(AttributionRow)).one())
        (result,) = replay(MagnetEngine(), cases(s, [f.public_id], idle_threshold_ms=IDLE))
    assert result.decision == stored


def test_the_focus_counts_but_never_decides_alone(engine: Engine, queue: WriteQueue) -> None:
    with Session(engine) as s, s.begin():
        pid = registry.add(s, ProjectChange(name="Atlas", add_paths=[(ATLAS, None)]), 1)
        choose(s, pid, T0 - 60_000)
    disk = Disk()
    disk.files[DOWNLOADS + r"\notes.pdf"] = 1
    live = LiveAttribution(IDLE, FakeClock(T0))
    arrive(pipeline(queue, disk, live), queue, DOWNLOADS + r"\notes.pdf")
    assert decisions(engine) == [("notes.pdf", "unsure", None)]  # the inbox proposes it
    queue.call(lambda s: choose(s, None, T0 + 1))  # what the user does later changes nothing
    with Session(engine) as s:
        f = s.scalars(select(FileRow)).one()
        stored = load(s.scalars(select(AttributionRow)).one())
        (result,) = replay(MagnetEngine(), cases(s, [f.public_id], idle_threshold_ms=IDLE))
    assert [(c.project_id, c.evidence[0].family) for c in stored.candidates] == [
        (pid, Family.FOCUS)
    ]
    assert result.decision == stored


def test_only_the_first_record_is_decided(engine: Engine, queue: WriteQueue) -> None:
    setup(engine)
    disk = Disk()
    path = DOWNLOADS + r"\notes.txt"
    disk.files[path] = 1
    pipe = pipeline(queue, disk, LiveAttribution(IDLE, FakeClock(T0)))
    arrive(pipe, queue, path)
    arrive(pipe, queue, path, FileEventKind.MODIFIED, ts=T0 + 60_000)
    assert len(decisions(engine)) == 1


def test_baseline_files_are_never_decided(engine: Engine, queue: WriteQueue) -> None:
    setup(engine)
    disk = Disk()
    disk.files[DOWNLOADS + r"\old.pdf"] = 1
    arrive(
        pipeline(queue, disk, LiveAttribution(IDLE, FakeClock(T0))),
        queue,
        DOWNLOADS + r"\old.pdf",
        source="baseline",
    )
    assert decisions(engine) == []


def test_a_rescan_find_goes_to_the_inbox_unless_its_folder_decides(
    engine: Engine, queue: WriteQueue
) -> None:
    pid = setup(engine)
    disk = Disk()
    disk.files[DOWNLOADS + r"\found.pdf"] = 1
    disk.files[ATLAS + r"\docs\found.md"] = 2
    pipe = pipeline(queue, disk, LiveAttribution(IDLE, FakeClock(T0)))
    arrive(pipe, queue, DOWNLOADS + r"\found.pdf", source="rescan")
    arrive(pipe, queue, ATLAS + r"\docs\found.md", source="rescan")
    assert decisions(engine) == [("found.pdf", "unattributed", None), ("found.md", "auto", pid)]


def test_a_failed_decision_keeps_the_file(engine: Engine, queue: WriteQueue) -> None:
    def broken(_s: Session, _file_id: int) -> None:
        raise RuntimeError("boom")

    disk = Disk()
    disk.files[DOWNLOADS + r"\a.pdf"] = 1
    pipe = pipeline(queue, disk, broken)
    arrive(pipe, queue, DOWNLOADS + r"\a.pdf")
    with Session(engine) as s:
        assert len(s.scalars(select(FileRow)).all()) == 1
    assert decisions(engine) == []
    assert pipe.stats.decision_errors == 1 and pipe.stats.errors == 0


def test_a_failed_decision_undoes_only_its_own_writes(engine: Engine, queue: WriteQueue) -> None:
    def half(s: Session, file_id: int) -> None:
        LiveAttribution(IDLE, FakeClock(T0))(s, file_id)  # stores a row...
        raise RuntimeError("...then fails")

    setup(engine)
    disk = Disk()
    disk.files[DOWNLOADS + r"\b.pdf"] = 1
    arrive(pipeline(queue, disk, half), queue, DOWNLOADS + r"\b.pdf")
    assert decisions(engine) == []
    with Session(engine) as s:
        assert len(s.scalars(select(FileRow)).all()) == 1


def test_without_projects_a_file_is_unattributed(engine: Engine, queue: WriteQueue) -> None:
    disk = Disk()
    disk.files[DOWNLOADS + r"\c.pdf"] = 1
    arrive(
        pipeline(queue, disk, LiveAttribution(IDLE, FakeClock(T0))), queue, DOWNLOADS + r"\c.pdf"
    )
    ((_name, outcome, _pid),) = decisions(engine)
    assert outcome == Outcome.UNATTRIBUTED.value
