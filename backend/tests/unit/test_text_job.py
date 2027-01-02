"""M7.6: the background job that reads the text of files. The reading itself is replaced
here; ``tests/integration/test_text_reading.py`` has the real one."""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, delete
from sqlalchemy.orm import Session

from magnet.core.clock import FakeClock
from magnet.database.models import FileRow, FileStatus
from magnet.engine import texts
from magnet.engine.status_report import _component_detail
from magnet.engine.texts import AGAIN_MS, LOOK_MS, QUIET_MS, TextJob
from magnet.privacy.exclusions import PATH, ExclusionRule, ExclusionSet
from magnet.privacy.pause import PauseControl
from magnet.privacy.redaction import PrivacyFilter
from magnet.text.documents import DocumentText, Problem, Unreadable
from magnet.text.permission import TextAccess, TextFolder, TextKind
from magnet.text.store import TextStore

T0 = 1_800_000_000_000
MINUTE = 60_000


class FakeReader:
    """Gives the contents of the file as its text, or does what ``answers`` says."""

    def __init__(self) -> None:
        self.asked: list[str] = []
        self.answers: dict[str, Any] = {}
        self.cost = 0.0  # CPU seconds per file
        self.used = 0.0
        self.closed = 0
        self.meanwhile: Callable[[], object] = lambda: None

    def read(self, path: str, kind: TextKind) -> DocumentText:
        return self._answer(Path(path).name, path, DocumentText(Path(path).read_text()))

    def read_pages(self, path: str, pages: tuple[int, ...]) -> DocumentText:
        name = f"{Path(path).name} {pages}"
        return self._answer(name, path, DocumentText(" ".join(f"page{n}" for n in pages)))

    def _answer(self, name: str, path: str, usual: DocumentText) -> DocumentText:
        self.asked.append(name)
        self.used += self.cost
        answer = self.answers.get(name, usual)
        self.meanwhile()
        if isinstance(answer, Problem):
            raise Unreadable(answer)
        assert isinstance(answer, DocumentText)
        return answer

    def cpu_s(self) -> float:
        return self.used

    def cancel(self) -> None:
        self.answers = dict.fromkeys(self.answers, Problem.NOT_NOW)

    def close(self) -> None:
        self.closed += 1


class Desk:
    def __init__(self, db: Engine, tmp: Path) -> None:
        self.db, self.folder = db, tmp / "docs"
        self.folder.mkdir()
        self.clock, self.time = FakeClock(T0), 0.0
        self.load: float | None = 0.1
        self.hashes_behind = False
        self.privacy = PrivacyFilter(ExclusionSet.from_rules([]))
        self.pause = PauseControl(tmp / "data", self.clock)
        self.store = TextStore(tmp / "data")
        self.access = TextAccess(self.privacy, self.pause, [TextFolder(str(self.folder), True)])
        self.reader = FakeReader()
        self.lowered = 0
        self.job = self.new_job()

    def new_job(self) -> TextJob:
        return TextJob(
            self.db, self.store, self.access, self.pause, self.clock,
            reader=self.reader,  # type: ignore[arg-type]
            load=lambda: self.load, others_first=lambda: self.hashes_behind,
            lower_priority=self._lower, timer=lambda: self.time,
        )  # fmt: skip

    def _lower(self) -> None:
        self.lowered += 1

    def add(self, name: str, body: str | None = None, seen: int = T0 - 10 * MINUTE) -> Path:
        path = self.folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(name if body is None else body)
        with Session(self.db) as s, s.begin():
            s.execute(delete(FileRow).where(FileRow.public_id == name))
            st = path.stat()
            s.add(FileRow(
                public_id=name, original_name=path.name, current_path=str(path),
                path_key=str(path).casefold(), size=st.st_size,
                fs_modified_at=st.st_mtime_ns // 1_000_000, first_seen_at=seen,
                last_seen_at=seen, status=FileStatus.PRESENT,
            ))  # fmt: skip
        return path

    def round(self, minutes: float = 1) -> list[str]:
        """Some time later. Which files were read?"""
        self.clock.advance(int(minutes * MINUTE))
        self.time += minutes * 60
        self.reader.asked = []
        self.job.run()
        return self.reader.asked


@pytest.fixture
def desk(engine: Engine, tmp_path: Path) -> Iterator[Desk]:
    yield Desk(engine, tmp_path)


def test_newest_first_and_each_only_once(desk: Desk) -> None:
    for n, name in enumerate(("old.txt", "new.pdf", "middle.docx")):
        desk.add(name, seen=T0 - (3 - n if n else 9) * 10 * MINUTE)
    desk.add("program.exe")
    desk.add("empty.txt", "")
    desk.add("Passwords.txt")
    assert desk.round() == ["middle.docx", "new.pdf", "old.txt"]
    assert desk.store.body("new.pdf") == "new.pdf"
    assert desk.job.stats.read == 3 and desk.job.stats.waiting == 0
    assert desk.round() == [] and desk.round(LOOK_MS / MINUTE) == []
    desk.job = desk.new_job()  # Magnet starts again
    assert desk.round() == [] and desk.job.stats.read == 3


def test_a_new_and_a_changed_file(desk: Desk) -> None:
    path = desk.add("a.txt")
    desk.round()
    desk.add("b.txt", seen=desk.clock.now_ms())
    assert desk.round(0.5) == []  # perhaps it still changes
    assert desk.round(0.6) == ["b.txt"]
    path.write_text("other")
    assert desk.round(20) == []  # the change is not recorded yet
    desk.add("a.txt", "another one", seen=desk.clock.now_ms())
    assert desk.round(2) == ["a.txt"] and desk.store.body("a.txt") == "another one"
    assert QUIET_MS == MINUTE


def test_while_no_folder_is_on_nothing_happens(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    desk.add("a.txt")
    desk.access.update([])
    monkeypatch.setattr(texts, "Session", None)  # not even a look at the database
    assert desk.round() == []
    assert not desk.store.path.exists() and desk.job.stats.folders == 0
    assert _component_detail("text", {"folders": 0}) == "off"


def test_only_in_the_folders_that_are_on(desk: Desk) -> None:
    for name in ("a.txt", "private/b.txt", "secret/c.txt"):
        desk.add(name)
    desk.access.update(
        [TextFolder(str(desk.folder), True), TextFolder(str(desk.folder / "private"), False)]
    )
    rule = ExclusionRule(PATH, str(desk.folder / "secret"))
    desk.privacy.update(ExclusionSet.from_rules([rule]))
    assert desk.round() == ["a.txt"]
    desk.access.update([TextFolder(str(desk.folder), True)])
    assert desk.round() == ["b.txt"]  # at once, not at the next look at all files
    desk.privacy.update(ExclusionSet.from_rules([]))
    assert desk.round() == ["c.txt"]


@pytest.mark.parametrize("what", ["off", "left out", "excluded", "paused", "changed", "gone"])
def test_what_happens_while_a_file_is_read(desk: Desk, what: str) -> None:
    path = desk.add("a.txt")
    rule = ExclusionRule(PATH, str(desk.folder))
    desk.reader.meanwhile = {
        "off": lambda: desk.access.update([]),
        "left out": lambda: desk.access.update(
            [TextFolder(str(desk.folder), True)], frozenset({"a.txt"})
        ),
        "excluded": lambda: desk.privacy.update(ExclusionSet.from_rules([rule])),
        "paused": lambda: desk.pause.pause(None),
        "changed": lambda: path.write_text("something longer"),
        "gone": path.unlink,
    }[what]
    assert desk.round() == ["a.txt"]
    assert not desk.store.path.exists()  # nothing was kept, not for a moment


def test_a_file_that_is_left_out(desk: Desk) -> None:
    for name in ("a.txt", "b.txt"):
        desk.add(name)
    on = [TextFolder(str(desk.folder), True)]
    desk.access.update(on, frozenset({"a.txt"}))
    assert desk.round() == ["b.txt"]
    desk.access.update(on)
    assert desk.round() == ["a.txt"]  # allowed again: at once


def test_it_waits_for_others(desk: Desk) -> None:
    desk.add("a.txt")
    desk.load = 0.9
    assert desk.round() == [] and desk.job.stats.postponed == 1
    desk.load, desk.hashes_behind = None, True
    assert desk.round() == []
    desk.hashes_behind = False
    desk.pause.pause(None)
    assert desk.round() == []
    desk.pause.resume()
    assert desk.round() == ["a.txt"]
    assert desk.lowered == 1


def test_it_uses_only_its_share_of_the_cpu(desk: Desk) -> None:
    for n in range(400):
        desk.add(f"{n}.txt")
    desk.reader.cost = 0.5
    done = sum(len(desk.round()) for _ in range(120))
    share = desk.reader.used / (120 * 60)
    assert 0.013 < share < 0.0165 and done == desk.reader.used / 0.5
    desk.reader.cost = 30.0  # one that takes long is paid for with waiting
    while not desk.round():
        pass
    pauses = 1
    while not desk.round():
        pauses += 1
    assert pauses > 30


def test_files_that_cannot_be_read(desk: Desk) -> None:
    desk.add("bad.pdf")
    desk.reader.answers["bad.pdf"] = Problem.DAMAGED
    assert desk.round() == ["bad.pdf"]
    assert (desk.job.stats.read, desk.job.stats.unreadable) == (0, 1)
    assert desk.round(10_000) == []  # not before it changes
    desk.add("bad.pdf", "now it is fine", seen=desk.clock.now_ms())
    desk.reader.answers.clear()
    assert desk.round(2) == ["bad.pdf"] and desk.job.stats.unreadable == 0


def test_a_file_that_takes_too_long_is_tried_three_times(desk: Desk) -> None:
    desk.add("slow.pdf")
    desk.reader.answers["slow.pdf"] = Problem.TOO_SLOW
    assert desk.round() == ["slow.pdf"]
    for wait in AGAIN_MS:
        assert desk.round(wait / MINUTE - 20) == []
        desk.job = desk.new_job()  # remembered also by the next Magnet
        assert desk.round(21) == ["slow.pdf"]
    assert desk.round(100_000) == []


def test_a_process_that_does_not_start_is_not_the_files_fault(desk: Desk) -> None:
    for name in ("a.txt", "b.txt"):
        desk.add(name)
    desk.reader.answers = dict.fromkeys(("a.txt", "b.txt"), Problem.NOT_STARTED)
    assert len(desk.round()) == 1
    assert desk.job.stats.not_working and desk.job.stats.waiting == 2
    assert not desk.store.path.exists() and desk.round(30) == []
    desk.reader.answers.clear()
    assert len(desk.round(31)) == 2 and not desk.job.stats.not_working


def test_a_windows_that_cannot_read_pictures(desk: Desk) -> None:
    for name in ("a.png", "b.png", "c.txt"):
        desk.add(name)
    desk.reader.answers = dict.fromkeys(("a.png", "b.png"), Problem.NO_RECOGNISER)
    assert len(desk.round()) == 2 and desk.round(20) == []  # one picture, and the text
    assert desk.job.stats.not_working and desk.store.body("c.txt") == "c.txt"
    desk.reader.answers.clear()
    desk.job = desk.new_job()
    assert sorted(desk.round()) == ["a.png", "b.png"]


def test_a_long_scan_is_read_in_steps_after_the_others(desk: Desk) -> None:
    desk.add("scan.pdf")
    desk.reader.answers["scan.pdf"] = DocumentText("title", scanned=tuple(range(1, 9)))
    assert desk.round() == ["scan.pdf"] and desk.job.stats.waiting == 1
    desk.add("new.txt", seen=desk.clock.now_ms() - QUIET_MS)
    # Of five pages, one was not reached.
    desk.reader.answers["scan.pdf (1, 2, 3, 4, 5)"] = DocumentText("one to four", scanned=(5,))
    assert desk.round() == ["new.txt", "scan.pdf (1, 2, 3, 4, 5)"]
    desk.job = desk.new_job()  # also after a new start
    assert desk.round() == ["scan.pdf (5, 6, 7, 8)"]
    assert desk.store.body("scan.pdf") == "title\none to four\npage5 page6 page7 page8"
    assert desk.round(20) == [] and desk.job.stats.waiting == 0


def test_a_scan_that_fails_keeps_what_it_has(desk: Desk) -> None:
    desk.add("scan.pdf")
    desk.reader.answers["scan.pdf"] = DocumentText("title", scanned=(1, 2))
    desk.reader.answers["scan.pdf (1, 2)"] = DocumentText("", scanned=(1, 2))  # no progress
    desk.round()
    assert desk.round() == ["scan.pdf (1, 2)"]
    assert desk.round(30) == [] and desk.store.body("scan.pdf") == "title"
    for wait in AGAIN_MS:
        assert desk.round(wait / MINUTE + 1) == ["scan.pdf (1, 2)"]
    assert desk.round(100_000) == [] and desk.store.body("scan.pdf") == "title"
    assert desk.job.stats.read == 1


def test_the_processes_end_when_there_is_nothing_to_do(desk: Desk) -> None:
    desk.add("a.txt")
    desk.reader.cost = 5.0
    desk.add("b.txt")
    desk.round()
    assert desk.reader.closed == 0  # one is waiting
    desk.round(10)
    assert desk.reader.closed == 1


def test_stopping_in_the_middle_of_a_file_is_no_failure(desk: Desk) -> None:
    desk.add("a.txt")
    desk.reader.answers["a.txt"] = Problem.NOT_NOW
    desk.reader.meanwhile = desk.job.cancel
    assert desk.round() == ["a.txt"]
    assert not desk.store.path.exists()


def test_a_file_that_is_not_as_recorded_is_not_read(desk: Desk) -> None:
    path = desk.add("a.txt")
    os.utime(path, (1, 1))
    assert desk.round() == []


def test_the_status_line() -> None:
    line = {"folders": 1, "read": 1200, "waiting": 3, "unreadable": 2}
    assert _component_detail("text", line) == "1,200 files read | 3 waiting | 2 cannot be read"
    assert "does not work" in _component_detail("text", {**line, "not_working": True})
