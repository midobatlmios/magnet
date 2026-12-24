"""M6.3: a missing file that is probably on another drive now."""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from io import StringIO
from pathlib import Path

import pytest
from sqlalchemy import Engine, inspect, select, text
from sqlalchemy.orm import Session

from magnet.attribution import Outcome
from magnet.core.clock import FakeClock, ms_to_datetime
from magnet.database import migrate
from magnet.database.engine import create_db_engine
from magnet.database.models import (
    AttributionRow,
    FileEventRow,
    FileEventSource,
    FileEventType,
    FileRow,
    FileStatus,
    HashKind,
    ReviewRow,
)
from magnet.database.repositories import files as repo
from magnet.database.write_queue import WriteQueue
from magnet.engine import forget
from magnet.engine.moved import SAME_TIME_MS, SETTLED_MS, UNREAD_MS, Fit, MoveMatcher, clear
from magnet.engine.reconcile import Reconciler
from magnet.privacy.exclusions import PATH, ExclusionRule, ExclusionSet
from magnet.privacy.pause import PauseControl
from magnet.privacy.redaction import PrivacyFilter
from magnet.search import cli
from magnet.search.parser import parse
from magnet.search.query import find
from tests.demo import MINUTE, Demo
from tests.web import NOW, Browser

T0, MODIFIED = 1_800_000_000_000, 1_700_000_000_000
W = FileEventSource.WATCHER
C, D = 11, -22  # volume serials


class Drives:
    """Records of files on two drives, without any real file."""

    def __init__(self, engine: Engine, queue: WriteQueue) -> None:
        self.engine, self.queue = engine, queue
        self.clock = FakeClock(T0 + 10 * MINUTE)
        self._ids = 0

    def add(
        self,
        path: str,
        content: str | None = "a",
        ts: int = T0,
        *,
        volume: int | None = -1,
        modified: int = MODIFIED,
        size: int = 5,
        kind: HashKind = HashKind.FULL,
    ) -> int:
        """``content=None``: it has no hash yet."""
        self._ids += 1
        if volume == -1:
            volume = C if path.startswith("C:") else D
        facts = repo.FileFacts(
            path=path,
            ts=ts,
            size=size,
            fs_modified_at=modified,
            volume_serial=volume,
            file_id_128=self._ids.to_bytes(16, "little") if volume is not None else None,
        )

        def store(s: Session) -> int:
            file_id = repo.record_present(s, facts, FileEventType.CREATED, W)
            if content is not None:
                row = s.get_one(FileRow, file_id)
                row.sha256, row.hash_kind = hashlib.sha256(content.encode()).hexdigest(), kind
            return file_id

        return self.queue.call(store)

    def delete(self, path: str, ts: int = T0 + 2 * MINUTE) -> None:
        self.queue.call(lambda s: repo.record_deleted(s, path, ts, W))

    def matcher(self, *excluded: str, pause: PauseControl | None = None) -> MoveMatcher:
        rules = [ExclusionRule(PATH, p) for p in excluded]
        privacy = PrivacyFilter(ExclusionSet.from_rules(rules))
        return MoveMatcher(self.engine, self.queue, privacy, self.clock, pause=pause)

    def match(self) -> dict[str, str]:
        """Runs once. Old path -> new path of every match there is."""
        self.matcher().run()
        return self.links()

    def links(self) -> dict[str, str]:
        with Session(self.engine) as s:
            rows = {r.id: r for r in s.scalars(select(FileRow))}
        for r in rows.values():
            assert (r.status is FileStatus.MOVED_PROBABLE) == (r.moved_to_id is not None)
        return {
            r.current_path: rows[r.moved_to_id].current_path for r in rows.values() if r.moved_to_id
        }


@pytest.fixture
def drives(engine: Engine) -> Iterator[Drives]:
    queue = WriteQueue(engine).start()
    yield Drives(engine, queue)
    queue.stop()


OLD, NEW = r"C:\Downloads\plan.pdf", r"D:\papers\plan.pdf"
SOON = T0 + MINUTE

# ------------------------------------------------------------------ what is a match


def test_the_same_content_on_another_drive(drives: Drives) -> None:
    """Two records, linked. Nothing claims that the file did move."""
    old, new = drives.add(OLD), drives.add(NEW, ts=SOON)
    assert drives.match() == {}  # both are there: a copy
    drives.delete(OLD)
    matcher = drives.matcher()
    assert (matcher.run(), matcher.matched, drives.links()) == (1, 1, {OLD: NEW})
    assert (matcher.run(), matcher.matched) == (0, 1)
    with Session(drives.engine) as s:
        events = s.execute(select(FileEventRow.file_id, FileEventRow.event_type)).all()
        assert s.get_one(FileRow, new).status is FileStatus.PRESENT
    assert [tuple(e) for e in events] == [
        (old, FileEventType.CREATED),
        (new, FileEventType.CREATED),
        (old, FileEventType.DELETED),
    ]


@pytest.mark.parametrize(
    "other",
    [
        {"content": "b"},
        {"content": None},
        {"modified": MODIFIED + SAME_TIME_MS + 1},
        {"modified": MODIFIED - SAME_TIME_MS - 1},
        {"size": 6},
        {"kind": HashKind.PARTIAL},
        {"volume": C},  # a move on one drive is followed by the ID
        {"volume": None, "path": r"C:\papers\plan.pdf"},
        {"ts": T0},  # it was there first, or both were there before Magnet
        {"ts": T0 - 1},
    ],
    ids=str,
)
def test_not_a_match(drives: Drives, other: dict[str, object]) -> None:
    drives.add(OLD)
    drives.add(**{"path": NEW, "ts": SOON, **other})  # type: ignore[arg-type]
    drives.delete(OLD)
    assert drives.match() == {}
    with Session(drives.engine) as s:
        assert s.scalars(select(FileRow.status).order_by(FileRow.id)).first() is FileStatus.MISSING


@pytest.mark.parametrize("off", [-SAME_TIME_MS, SAME_TIME_MS])
def test_a_usb_stick_rounds_the_time(drives: Drives, off: int) -> None:
    drives.add(OLD)
    drives.add(NEW, ts=SOON, modified=MODIFIED + off)
    drives.delete(OLD)
    assert drives.match() == {OLD: NEW}


def test_without_a_serial_number_the_drive_letter_decides(drives: Drives) -> None:
    drives.add(OLD)
    drives.add(NEW, ts=SOON, volume=None)
    drives.delete(OLD)
    assert drives.match() == {OLD: NEW}


def test_a_new_name_on_the_way(drives: Drives) -> None:
    drives.add(OLD)
    drives.add(r"D:\papers\final.pdf", ts=SOON)
    drives.delete(OLD)
    assert drives.match() == {OLD: r"D:\papers\final.pdf"}


# ------------------------------------------------------------------ several that fit


def test_a_folder_with_equal_files(drives: Drives) -> None:
    """Each file finds the one that has its place in the folder."""
    names = [r"atlas\web\LICENSE", r"atlas\api\LICENSE", r"atlas\LICENSE"]
    for n in names:
        drives.add(rf"C:\work\{n}")
    for n in names:
        drives.add(rf"D:\{n}", ts=SOON)
    for n in names:
        drives.delete(rf"C:\work\{n}")
    assert drives.match() == {rf"C:\work\{n}": rf"D:\{n}" for n in names}


def test_two_that_fit_equally_well_are_no_match(drives: Drives) -> None:
    drives.add(OLD)
    drives.add(NEW, ts=SOON)
    drives.add(r"D:\copies\plan.pdf", ts=SOON)
    drives.delete(OLD)
    assert drives.match() == {}


def test_one_file_takes_the_place_of_one_other(drives: Drives) -> None:
    drives.add(OLD)
    drives.add(r"C:\papers\plan.pdf")
    drives.add(NEW, ts=SOON)
    drives.delete(OLD)
    drives.delete(r"C:\papers\plan.pdf")
    best = {r"C:\papers\plan.pdf": NEW}
    assert drives.match() == best
    assert drives.match() == best  # and the other one does not get it later either


def test_the_name_it_arrived_with_counts(drives: Drives) -> None:
    drives.add(OLD)
    drives.add(NEW, ts=SOON)
    drives.add(r"D:\papers\other.pdf", ts=SOON)
    facts = repo.FileFacts(path=r"D:\papers\signed.pdf", ts=SOON + 1)
    drives.queue.call(lambda s: repo.record_moved(s, NEW, facts, W))
    drives.delete(OLD)
    assert drives.match() == {OLD: r"D:\papers\signed.pdf"}


def test_only_clear_pairs() -> None:
    best, tie, other = Fit(1, 10, 3), Fit(2, 20, 1), Fit(2, 21, 1)
    assert clear([]) == []
    assert clear([Fit(1, 11, 2), best, Fit(3, 10, 2), tie, other]) == [best]


# ------------------------------------------------------------------ when


def test_it_waits_until_the_move_is_over(drives: Drives) -> None:
    drives.add(OLD)
    drives.add(NEW, ts=SOON)
    drives.delete(OLD, ts=drives.clock.now_ms() - SETTLED_MS + 1)
    assert drives.match() == {}
    drives.clock.advance(1)
    assert drives.match() == {OLD: NEW}


def test_it_waits_for_a_file_that_may_fit_better(drives: Drives) -> None:
    """But not forever: some files can never be read."""
    drives.add(OLD)
    drives.add(NEW, ts=SOON)
    drives.add(r"D:\Downloads\plan.pdf", None, ts=SOON)
    drives.add(r"D:\Downloads\other.pdf", None, ts=SOON, size=6)
    drives.delete(OLD)
    assert drives.match() == {}
    drives.clock.advance(SOON + UNREAD_MS - drives.clock.now_ms())
    assert drives.match() == {OLD: NEW}


def test_not_while_paused_and_never_to_an_excluded_place(drives: Drives, tmp_path: Path) -> None:
    drives.add(OLD)
    drives.add(NEW, ts=SOON)
    drives.delete(OLD)
    pause = PauseControl(tmp_path, drives.clock)
    pause.pause()
    assert drives.matcher(pause=pause).run() == 0
    assert drives.matcher(r"D:\papers").run() == 0
    pause.resume()
    assert drives.matcher(pause=pause).run() == 1


def test_what_changed_in_the_meantime_is_not_marked(drives: Drives) -> None:
    old, new = drives.add(OLD), drives.add(NEW, ts=SOON)
    extra = drives.add(r"C:\papers\plan.pdf")

    def mark(*pairs: tuple[int, int]) -> int:
        return drives.queue.call(lambda s: repo.mark_moved(s, pairs))

    assert mark((old, new)) == 0  # present again
    drives.delete(OLD)
    drives.delete(r"C:\papers\plan.pdf")
    changed = drives.add(r"D:\papers\b.pdf", "b", ts=SOON)
    assert mark((old, changed)) == 0  # other content now
    assert mark((old, new), (extra, new)) == 1  # taken
    drives.delete(NEW)
    assert mark((extra, new)) == 0
    assert drives.links() == {OLD: NEW}  # what it was is still known


# ------------------------------------------------------------------ afterwards


def test_a_new_file_at_the_old_path_gets_its_own_record(drives: Drives) -> None:
    old, new = drives.add(OLD), drives.add(NEW, ts=SOON)
    drives.delete(OLD)
    drives.match()
    again = drives.add(OLD, "b", ts=T0 + 5 * MINUTE)
    assert again not in (old, new)
    facts = repo.FileFacts(path=r"C:\Downloads\x.pdf", ts=T0 + 6 * MINUTE)
    drives.queue.call(lambda s: repo.record_moved(s, OLD, facts, W))
    with Session(drives.engine) as s:
        assert s.get_one(FileRow, again).current_path == r"C:\Downloads\x.pdf"
    assert drives.links() == {OLD: NEW}


def test_there_and_back_again(drives: Drives) -> None:
    drives.add(OLD)
    drives.add(NEW, ts=SOON)
    drives.delete(OLD)
    drives.match()
    third = drives.add(OLD, ts=T0 + 5 * MINUTE)
    drives.delete(NEW, ts=T0 + 6 * MINUTE)
    drives.match()
    with Session(drives.engine) as s:
        found = s.execute(select(FileRow.status, FileRow.moved_to_id).order_by(FileRow.id)).all()
    assert [tuple(r) for r in found] == [
        (FileStatus.MOVED_PROBABLE, 2),
        (FileStatus.MOVED_PROBABLE, third),
        (FileStatus.PRESENT, None),
    ]


@pytest.mark.parametrize("live", [True, False])
def test_found_by_its_id_it_is_certain(drives: Drives, live: bool) -> None:
    """It comes back out of the Recycle Bin, or turns up in another followed folder."""
    old = drives.add(OLD)
    drives.add(NEW, ts=SOON)
    drives.delete(OLD)
    drives.match()
    place = r"C:\Desktop\plan.pdf"
    privacy = PrivacyFilter(ExclusionSet.from_rules([]))
    looking = Reconciler(
        [r"C:\Desktop"],
        privacy,
        locate=lambda _v, i, _p: place if i[0] == 1 else None,
        real=lambda _p: None,
    )
    assert looking.found_again(drives.engine) == [place]
    facts = repo.FileFacts(
        path=place, ts=T0 + 5 * MINUTE, size=5, fs_modified_at=MODIFIED, volume_serial=C,
        file_id_128=(1).to_bytes(16, "little"),
    )  # fmt: skip
    if live:
        drives.queue.call(lambda s: repo.record_moved(s, OLD, facts, W))
    else:
        drives.queue.call(lambda s: repo.record_present(s, facts, FileEventType.CREATED, W))
    with Session(drives.engine) as s:
        row = s.get_one(FileRow, old)
        assert (row.current_path, row.status) == (place, FileStatus.PRESENT)
    assert drives.links() == {} and drives.match() == {}


def test_everything_can_be_deleted(drives: Drives, monkeypatch: pytest.MonkeyPatch) -> None:
    """In steps of any size, although one record points to another."""
    drives.add(OLD)
    drives.add(NEW, ts=SOON)
    drives.delete(OLD)
    drives.match()
    monkeypatch.setattr(forget, "BATCH", 1)
    forget.forget(drives.queue.call, everything=True)
    with Session(drives.engine) as s:
        assert s.scalars(select(FileRow.id)).all() == []


# ------------------------------------------------------------------ the database


def test_the_migration_keeps_every_file(tmp_path: Path) -> None:
    db = tmp_path / "m.db"
    migrate.upgrade(db)
    migrate.downgrade(db, "0013")
    engine = create_db_engine(db)
    try:
        assert "moved_to_id" not in {c["name"] for c in inspect(engine).get_columns("files")}
        with engine.begin() as c:
            c.execute(
                text(
                    "INSERT INTO files (id, public_id, original_name, current_path, "
                    "first_seen_at, last_seen_at, status, in_project_path, "
                    "arrived_while_not_running, baseline, path_key) "
                    "VALUES (7, 'p', 'a', 'C:\\a', 1, 1, 'present', 0, 0, 0, 'c:\\a')"
                )
            )
            c.execute(
                text(
                    "INSERT INTO file_events (file_id, event_type, new_path, ts, source) "
                    "VALUES (7, 'created', 'C:\\a', 1, 'watcher')"
                )
            )
        assert migrate.upgrade(db) == migrate.head_revision()
        with Session(engine) as s:
            assert s.get_one(FileRow, 7).moved_to_id is None
            assert s.scalars(select(FileEventRow.file_id)).all() == [7]
            assert s.execute(text("PRAGMA foreign_key_check")).all() == []
    finally:
        engine.dispose()


def test_looking_for_matches_reads_only_missing_files_with_a_hash(engine: Engine) -> None:
    """Every minute, also with 100,000 files."""
    with engine.connect() as c:
        plan = c.execute(
            text(
                "EXPLAIN QUERY PLAN SELECT n.id FROM files AS o JOIN files AS n "
                "ON n.status = 'present' AND n.sha256 = o.sha256 "
                "WHERE o.status = 'missing' AND o.sha256 IS NOT NULL"
            )
        ).all()
    assert [str(r[-1]).count("ix_files_status_sha256") for r in plan] == [1, 1]


# ------------------------------------------------------------------ what the user sees


@pytest.fixture
def linked(s: Session, d: Demo) -> tuple[int, int]:
    """A file with an answer that is probably on drive D now, where it waits in the inbox."""
    atlas = d.project("Atlas")
    old = d.file("plan <1>.pdf", 9 * MINUTE)
    decision = d.decided(old, Outcome.AUTO, (atlas, 0.9))
    new = d.file("plan <1>.pdf", 5 * MINUTE, folder=r"D:\papers")
    d.decided(new, Outcome.UNATTRIBUTED)
    row = s.get_one(FileRow, old)
    row.status, row.moved_to_id = FileStatus.MOVED_PROBABLE, new
    s.commit()
    assert decision
    return old, new


def test_the_pages_show_both_places(
    s: Session, d: Demo, web: Browser, linked: tuple[int, int]
) -> None:
    old, new = (d.public(i) for i in linked)
    page = web.get(f"/files/{old}")
    assert "Probably now" in page and "probably moved" in page
    assert rf'<a href="/files/{new}">D:\papers\plan &lt;1&gt;.pdf</a>' in page
    page = web.get(f"/files/{new}")
    assert "Probably before" in page and "project Atlas" in page and f"/files/{old}" in page
    page = web.get("/inbox")
    assert "Probably moved from" in page and "(Atlas)" in page
    page = web.get("/search?q=plan&status=moved")
    assert "probably moved" in page and "not there any more" not in page.split("</form>", 1)[1]


def test_the_records_and_answers_stay_apart(s: Session, linked: tuple[int, int]) -> None:
    decided = s.execute(select(AttributionRow.file_id, AttributionRow.outcome)).all()
    assert [f for f, _ in decided] == list(linked)
    assert len({o for _, o in decided}) == 2 and s.scalars(select(ReviewRow)).all() == []


def test_search_knows_both_places(s: Session, linked: tuple[int, int]) -> None:
    result = find(s, parse("plan", ms_to_datetime(NOW).date()))
    new, old = result.files
    assert old.moved_to is not None and old.moved_to.path == new.path
    assert new.moved_from is not None and new.moved_from.project == "Atlas"
    assert (old.moved_from, new.moved_to, new.moved_from.moved_to) == (None, None, None)
    out = StringIO()
    cli._print_files(result, out)
    assert "  now       D:\\papers\\plan <1>.pdf  (the same content)\n" in out.getvalue()
