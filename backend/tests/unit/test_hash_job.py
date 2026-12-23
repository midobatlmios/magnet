"""M6.2: the background job that gives files their hash, and what the record keeps."""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from magnet.core.background import CpuLoad, system_times
from magnet.core.clock import FakeClock
from magnet.core.config import load_settings
from magnet.core.errors import ConfigError
from magnet.database.models import FileEventSource, FileEventType, FileRow, FileStatus, HashKind
from magnet.database.repositories import files as repo
from magnet.database.write_queue import WriteQueue
from magnet.engine import hashes
from magnet.engine.hashes import HashJob
from magnet.files import hashing
from magnet.privacy.exclusions import PATH, ExclusionRule, ExclusionSet
from magnet.privacy.pause import PauseControl
from magnet.privacy.redaction import PrivacyFilter

T0 = 1_800_000_000_000
LATER = T0 + 10 * 60_000
W = FileEventSource.WATCHER


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def queue(engine: Engine) -> Iterator[WriteQueue]:
    q = WriteQueue(engine).start()
    yield q
    q.stop()


class Desk:
    """Files on the disk that are recorded, and the job that hashes them."""

    def __init__(self, engine: Engine, queue: WriteQueue, folder: Path) -> None:
        self.engine, self.queue, self.folder = engine, queue, folder
        self.clock = FakeClock(LATER)
        self.idle, self.load = 0, 0.1
        self.lowered = 0

    def job(self, *excluded: Path, **kw: object) -> HashJob:
        rules = [ExclusionRule(PATH, str(p)) for p in excluded]
        given = {
            "idle_ms": lambda: self.idle,
            "load": lambda: self.load,
            "lower_priority": self._lower,
            **kw,
        }
        privacy = PrivacyFilter(ExclusionSet.from_rules(rules))
        return HashJob(self.engine, self.queue, privacy, self.clock, **given)  # type: ignore[arg-type]

    def _lower(self) -> None:
        self.lowered += 1

    def facts(self, path: Path, ts: int = T0, **kw: object) -> repo.FileFacts:
        st = path.stat()
        given = {
            "path": str(path),
            "ts": ts,
            "size": st.st_size,
            "fs_modified_at": st.st_mtime_ns // 1_000_000,
            **kw,
        }
        return repo.FileFacts(**given)  # type: ignore[arg-type]

    def record(self, facts: repo.FileFacts, kind: FileEventType = FileEventType.CREATED) -> int:
        return self.queue.call(lambda s: repo.record_present(s, facts, kind, W))

    def add(self, name: str, data: bytes, ts: int = T0) -> int:
        path = self.folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return self.record(self.facts(path, ts))

    def hashes(self) -> dict[str, tuple[str, HashKind] | None]:
        with Session(self.engine) as s:
            return {
                r.original_name: (r.sha256, r.hash_kind) if r.sha256 and r.hash_kind else None
                for r in s.scalars(select(FileRow))
            }


@pytest.fixture
def desk(engine: Engine, queue: WriteQueue, tmp_path: Path) -> Desk:
    return Desk(engine, queue, tmp_path / "Downloads")


def test_every_file_gets_its_hash_once(desk: Desk) -> None:
    desk.add("a.pdf", b"one")
    desk.add("b.pdf", b"two")
    desk.add("empty.txt", b"")  # like every other empty file: nothing to recognise
    job = desk.job()
    assert (job.run(), job.run()) == (2, 0)
    full = HashKind.FULL
    assert desk.hashes() == {
        "a.pdf": (sha(b"one"), full),
        "b.pdf": (sha(b"two"), full),
        "empty.txt": None,
    }
    assert (job.stats.hashed, job.stats.waiting, desk.lowered) == (2, 0, 1)


def test_files_outside_projects_first_then_the_newest(desk: Desk) -> None:
    for name, ts in (("old.pdf", 1), ("new.pdf", 3), ("code.ts", 4), ("mid.pdf", 2)):
        desk.add(name, name.encode(), ts)
    with Session(desk.engine) as s, s.begin():
        s.scalars(select(FileRow).where(FileRow.original_name == "code.ts")).one()
        for row in s.scalars(select(FileRow)):
            row.in_project_path = row.original_name == "code.ts"
    with Session(desk.engine) as s:
        order = [Path(f.path).name for f in repo.without_hash(s, LATER)]
    assert order == ["new.pdf", "mid.pdf", "old.pdf", "code.ts"]


def test_a_file_that_still_changes_waits(desk: Desk) -> None:
    desk.add("notes.md", b"draft", ts=LATER - 1_000)
    job = desk.job()
    assert job.run() == 0
    desk.clock.advance(60_000)
    assert job.run() == 1


def test_not_while_busy_paused_or_out_of_time(desk: Desk, tmp_path: Path) -> None:
    desk.add("a.pdf", b"one")
    pause = PauseControl(tmp_path, desk.clock)
    job = desk.job(pause=pause)
    desk.load = 0.9
    assert job.run() == 0 and job.stats.postponed == 1
    desk.load = 0.1
    pause.pause()
    assert job.run() == 0
    pause.resume()
    out_of_time = desk.job(cpu_s=0.0)
    assert out_of_time.run() == 0 and out_of_time.stats.waiting == 1
    stopping = desk.job()
    stopping.cancel()
    assert stopping.run() == 0
    assert job.run() == 1


def test_excluded_files_are_never_read(desk: Desk) -> None:
    desk.add("Private/tax.pdf", b"secret")
    desk.add("a.pdf", b"one")
    job = desk.job(desk.folder / "Private")
    assert job.run() == 1 and job.stats.waiting == 0
    assert desk.hashes()["tax.pdf"] is None


def test_large_files_only_when_nobody_is_there(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hashing, "AT_ONCE", 10)
    monkeypatch.setattr(hashing, "_CHUNK", 8)
    desk.add("small.txt", b"small")
    desk.add("large.zip", bytes(40))
    job = desk.job()
    assert job.run() == 1 and job.stats.waiting == 1
    assert desk.job(idle_ms=None).run() == 0  # nobody can say whether somebody is there

    looks = iter([60_000, 60_000, 0])  # the user comes back while it is read
    job = desk.job(idle_ms=lambda: next(looks, 0))
    assert job.run() == 0
    assert desk.hashes()["large.zip"] is None
    desk.idle = 60_000
    assert desk.job().run() == 1
    assert desk.hashes()["large.zip"] == (sha(bytes(40)), HashKind.FULL)


def test_an_interrupted_file_is_not_put_off(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hashing, "AT_ONCE", 10)
    desk.add("large.zip", bytes(40))
    looks = iter([60_000, 0])
    job = desk.job(idle_ms=lambda: next(looks, 60_000))
    assert (job.run(), job.run()) == (0, 1)


def test_very_large_files_get_a_partial_hash(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hashes, "MB", 1)  # so that 20 "MB" are 20 bytes
    monkeypatch.setattr(hashing, "PART", 4)
    desk.add("film.mkv", bytes(range(30)))
    assert desk.job(partial_over_mb=20).run() == 1
    found = desk.hashes()["film.mkv"]
    assert found is not None and found[1] is HashKind.PARTIAL


def test_an_unreadable_file_is_tried_again_after_an_hour(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk.add("a.pdf", b"one")
    tries: list[str] = []

    def locked(path: str, *_a: object, **_k: object) -> None:
        tries.append(path)

    monkeypatch.setattr(hashes, "fingerprint", locked)
    job = desk.job()
    assert (job.run(), job.run(), len(tries), job.stats.waiting) == (0, 0, 1, 1)
    desk.clock.advance(3_600_000)
    job.run()
    assert len(tries) == 2


# ------------------------------------------------------------------ what the record keeps


def test_a_change_clears_the_hash_and_nothing_else_does(desk: Desk) -> None:
    file_id = desk.add("a.pdf", b"one")
    path = desk.folder / "a.pdf"
    job = desk.job()
    job.run()
    kept = (sha(b"one"), HashKind.FULL)

    desk.record(desk.facts(path, T0 + 1))  # seen again
    moved = path.rename(desk.folder / "b.pdf")
    facts = desk.facts(moved, T0 + 2)
    desk.queue.call(lambda s: repo.record_moved(s, str(path), facts, W))
    assert desk.hashes() == {"a.pdf": kept}
    desk.queue.call(lambda s: repo.record_deleted(s, str(moved), T0 + 3, W))
    assert desk.hashes() == {"a.pdf": kept}  # a missing file is what the hash is for
    desk.record(facts)
    assert desk.hashes() == {"a.pdf": kept}

    moved.write_bytes(b"three")
    assert desk.record(desk.facts(moved, T0 + 4), FileEventType.MODIFIED) == file_id
    assert desk.hashes() == {"a.pdf": None}
    job.run()
    assert desk.hashes() == {"a.pdf": (sha(b"three"), HashKind.FULL)}


def test_another_file_at_the_same_path_has_no_hash_yet(desk: Desk) -> None:
    desk.add("a.pdf", b"one")
    path = desk.folder / "a.pdf"
    first = desk.facts(path, volume_serial=1, file_id_128=b"\x01" * 16)
    desk.record(first, FileEventType.MODIFIED)
    desk.job().run()
    desk.record(first)
    assert desk.hashes()["a.pdf"] is not None
    # Replaced by a copy with the same size and time, for example out of an archive
    second = desk.facts(path, volume_serial=1, file_id_128=b"\x02" * 16)
    desk.record(second, FileEventType.MODIFIED)
    assert desk.hashes()["a.pdf"] is None


def test_a_hash_is_only_stored_for_the_file_that_was_read(desk: Desk) -> None:
    desk.add("a.pdf", b"one")
    with Session(desk.engine) as s:
        (before,) = repo.without_hash(s, LATER)
    (desk.folder / "a.pdf").write_bytes(b"changed meanwhile")
    desk.record(desk.facts(desk.folder / "a.pdf", T0 + 1), FileEventType.MODIFIED)
    stored = desk.queue.call(lambda s: repo.set_hashes(s, [(before, "0" * 64, HashKind.FULL)]))
    assert stored == 0 and desk.hashes()["a.pdf"] is None


def test_missing_files_are_not_hashed(desk: Desk) -> None:
    desk.add("a.pdf", b"one")
    path = desk.folder / "a.pdf"
    desk.queue.call(lambda s: repo.record_deleted(s, str(path), T0, W))
    assert desk.job().run() == 0
    with Session(desk.engine) as s:
        assert s.scalars(select(FileRow.status)).one() is FileStatus.MISSING


# ------------------------------------------------------------------ how busy the PC is


def test_cpu_load_between_two_looks() -> None:
    looks = iter([(100, 200), (150, 300), (150, 300), (150, 400), None, (0, 0)])
    load = CpuLoad(lambda: next(looks))
    assert [load.since_last() for _ in range(5)] == [0.5, None, 1.0, None, None]


@pytest.mark.windows
def test_windows_knows_how_busy_it_is() -> None:
    times = system_times()
    assert times is not None and 0 < times[0] < times[1]


def test_the_setting(tmp_path: Path) -> None:
    assert load_settings().hash_partial_over_mb == 512
    with pytest.raises(ConfigError):
        load_settings(hash_partial_over_mb=15)
