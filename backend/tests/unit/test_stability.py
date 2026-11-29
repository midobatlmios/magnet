"""M1.11: stability gate and de-duplication with a fake clock and fake stat."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import PureWindowsPath

import pytest

from magnet.core.clock import FakeClock
from magnet.core.config import load_settings
from magnet.core.errors import ConfigError
from magnet.core.observations import FileEventKind, FileObservation
from magnet.files.stability import StabilityGate, os_stat

ROOT = r"C:\Users\PC\Downloads"
T0 = 1_800_000_000_000
SEC = 1_000
C, M, D, MV, B = (
    FileEventKind.CREATED,
    FileEventKind.MODIFIED,
    FileEventKind.DELETED,
    FileEventKind.MOVED,
    FileEventKind.BURST,
)


def p(name: str) -> str:
    return str(PureWindowsPath(ROOT, name))


@dataclass
class FakeDisk:
    files: dict[str, tuple[int, int]] = field(default_factory=dict)
    pending: set[str] = field(default_factory=set)
    broken: set[str] = field(default_factory=set)
    looks: int = 0

    def stat(self, path: str) -> tuple[int, int] | None:
        self.looks += 1
        if path in self.broken:
            raise PermissionError(path)
        return self.files.get(path)

    def write(self, name: str, size: int, mtime: int) -> None:
        self.files[p(name)] = (size, mtime)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(T0)


@pytest.fixture
def disk() -> FakeDisk:
    return FakeDisk()


@pytest.fixture
def out() -> list[FileObservation]:
    return []


@pytest.fixture
def gate(clock: FakeClock, disk: FakeDisk, out: list[FileObservation]) -> StabilityGate:
    return StabilityGate(
        out.append,
        clock,
        stat=disk.stat,
        is_pending=lambda path: path in disk.pending,
        checks=3,
        interval_ms=SEC,
        dedup_ms=2 * SEC,
        delete_hold_ms=5 * SEC,
        max_wait_ms=60 * SEC,
    )


def ob(
    ts: int, kind: FileEventKind, name: str, dest: str | None = None, **kw: object
) -> FileObservation:
    return FileObservation(ts, kind, p(name), ROOT, dest_path=p(dest) if dest else None, **kw)  # type: ignore[arg-type]


def run(gate: StabilityGate, clock: FakeClock, seconds: int) -> None:
    for _ in range(seconds):
        clock.advance(SEC)
        gate.tick()


def kinds(out: list[FileObservation]) -> list[tuple[FileEventKind, str]]:
    return [(o.kind, PureWindowsPath(o.path).name) for o in out]


# ------------------------------------------------------------------ stability


def test_stable_file_released_after_three_looks(
    gate: StabilityGate, clock: FakeClock, disk: FakeDisk, out: list[FileObservation]
) -> None:
    disk.write("a.pdf", 100, 1)
    gate.submit(ob(T0 - 2 * SEC, C, "a.pdf"))  # arrives 2 s late from the watcher hold
    run(gate, clock, 2)
    assert out == []
    run(gate, clock, 1)
    assert out == [ob(T0 - 2 * SEC, C, "a.pdf")]  # original arrival time kept


def test_growing_file_waits_until_it_stops(
    gate: StabilityGate, clock: FakeClock, disk: FakeDisk, out: list[FileObservation]
) -> None:
    gate.submit(ob(T0, C, "big.zip"))
    for i in range(10):  # still being written for 10 s
        disk.write("big.zip", 1_000 * (i + 1), i)
        run(gate, clock, 1)
    assert out == []  # the last look saw the final size for the first time (1 of 3)
    run(gate, clock, 1)
    assert out == []  # 2 identical looks in a row
    run(gate, clock, 1)
    assert kinds(out) == [(C, "big.zip")]  # 3 identical looks: 2 s after the last write


def test_ticks_faster_than_interval_do_not_count(
    gate: StabilityGate, clock: FakeClock, disk: FakeDisk, out: list[FileObservation]
) -> None:
    disk.write("a.txt", 1, 1)
    gate.submit(ob(T0, C, "a.txt"))
    for _ in range(20):
        clock.advance(100)  # 20 ticks in 2 s
        gate.tick()
    assert out == []
    assert disk.looks <= 3


def test_events_while_waiting_merge_into_one(
    gate: StabilityGate, clock: FakeClock, disk: FakeDisk, out: list[FileObservation]
) -> None:
    disk.write("a.png", 5, 1)
    gate.submit(ob(T0, C, "a.png"))
    for i in range(1, 6):
        gate.submit(ob(T0 + i * 100, M, "a.png"))
    run(gate, clock, 3)
    assert kinds(out) == [(C, "a.png")]
    assert out[0].ts == T0
    assert gate.stats.merged == 5


def test_rescan_first_then_watcher_counts_as_live_arrival(
    gate: StabilityGate, clock: FakeClock, disk: FakeDisk, out: list[FileObservation]
) -> None:
    """M1.24: a rescan can reach the gate before the watcher's held event for the same
    file. The file arrived live: earliest time and the watcher's source win, so it
    still gets live context (screenshots)."""
    disk.write("Screenshot 1.png", 5, 1)
    gate.submit(ob(T0 + SEC, C, "Screenshot 1.png", source="rescan"))
    gate.submit(ob(T0, C, "Screenshot 1.png"))  # the watcher's, held 1 s longer
    run(gate, clock, 3)
    assert [(o.ts, o.source) for o in out] == [(T0, "watcher")]


def test_rescan_merged_into_rescan_stays_rescan(
    gate: StabilityGate, clock: FakeClock, disk: FakeDisk, out: list[FileObservation]
) -> None:
    disk.write("a.txt", 5, 1)
    gate.submit(ob(T0, C, "a.txt", source="startup"))
    gate.submit(ob(T0 + SEC, M, "a.txt", source="rescan"))
    run(gate, clock, 3)
    assert [o.source for o in out] == ["startup"]


def test_change_while_waiting_restarts_the_count(
    gate: StabilityGate, clock: FakeClock, disk: FakeDisk, out: list[FileObservation]
) -> None:
    disk.write("a.txt", 1, 1)
    gate.submit(ob(T0, C, "a.txt"))
    run(gate, clock, 2)
    gate.submit(ob(T0 + 2 * SEC, M, "a.txt"))
    run(gate, clock, 2)
    assert out == []
    run(gate, clock, 1)
    assert kinds(out) == [(C, "a.txt")]


def test_never_settling_file_released_after_max_wait(
    gate: StabilityGate, clock: FakeClock, disk: FakeDisk, out: list[FileObservation]
) -> None:
    gate.submit(ob(T0, C, "app.log"))
    for i in range(61):
        disk.write("app.log", i, i)
        run(gate, clock, 1)
    assert kinds(out) == [(C, "app.log")]
    assert gate.stats.forced == 1


def test_stat_errors_retried_not_fatal(
    gate: StabilityGate, clock: FakeClock, disk: FakeDisk, out: list[FileObservation]
) -> None:
    disk.write("locked.pst", 9, 9)
    disk.broken.add(p("locked.pst"))
    gate.submit(ob(T0, C, "locked.pst"))
    run(gate, clock, 5)
    assert out == [] and gate.stats.stat_errors == 5
    disk.broken.clear()
    run(gate, clock, 3)
    assert kinds(out) == [(C, "locked.pst")]


# ------------------------------------------------------------------ duplicates


def test_late_modified_after_release_is_a_duplicate(
    gate: StabilityGate, clock: FakeClock, disk: FakeDisk, out: list[FileObservation]
) -> None:
    disk.write("a.pdf", 1, 1)
    gate.submit(ob(T0, C, "a.pdf"))
    run(gate, clock, 3)
    gate.submit(ob(T0 + 1_500, M, "a.pdf"))  # Windows' trailing "modified" on close
    run(gate, clock, 5)
    assert kinds(out) == [(C, "a.pdf")]
    assert gate.stats.duplicates == 1


def test_quick_real_edit_is_not_mistaken_for_a_duplicate(
    gate: StabilityGate, clock: FakeClock, disk: FakeDisk, out: list[FileObservation]
) -> None:
    """Found on a real disk: a change 1.5 s after release was dropped by a time-only rule."""
    disk.write("a.txt", 1, 1)
    gate.submit(ob(T0, C, "a.txt"))
    run(gate, clock, 3)
    disk.write("a.txt", 2, 2)  # content really changed
    gate.submit(ob(T0 + 1_500, M, "a.txt"))
    run(gate, clock, 3)
    assert kinds(out) == [(C, "a.txt"), (M, "a.txt")]
    assert gate.stats.duplicates == 0


def test_same_file_reported_twice_as_created_is_one(
    gate: StabilityGate, clock: FakeClock, disk: FakeDisk, out: list[FileObservation]
) -> None:
    """Startup: the watcher and the catch-up scan both report a file that just arrived."""
    disk.write("new.pdf", 7, 7)
    gate.submit(ob(T0, C, "new.pdf"))
    run(gate, clock, 3)
    gate.submit(ob(T0 + 4 * SEC, C, "new.pdf", source="startup"))
    run(gate, clock, 3)
    assert kinds(out) == [(C, "new.pdf")]
    assert gate.stats.duplicates == 1


def test_real_later_edit_is_kept(
    gate: StabilityGate, clock: FakeClock, disk: FakeDisk, out: list[FileObservation]
) -> None:
    disk.write("notes.md", 1, 1)
    gate.submit(ob(T0, C, "notes.md"))
    run(gate, clock, 3)
    disk.write("notes.md", 2, 2)
    gate.submit(ob(T0 + 60 * SEC, M, "notes.md"))
    run(gate, clock, 3)
    assert kinds(out) == [(C, "notes.md"), (M, "notes.md")]


# ------------------------------------------------------------------ deletes and replace-saves


def test_replace_save_of_known_file_is_one_modify(
    gate: StabilityGate, clock: FakeClock, disk: FakeDisk, out: list[FileObservation]
) -> None:
    disk.write("thesis.docx", 10, 1)
    gate.submit(ob(T0, C, "thesis.docx"))
    run(gate, clock, 3)
    # Word: original renamed away (tracker → deleted), temp renamed in (tracker → created)
    gate.submit(ob(T0 + 30 * SEC, D, "thesis.docx"))
    disk.write("thesis.docx", 11, 2)
    gate.submit(ob(T0 + 30 * SEC + 50, C, "thesis.docx", temp_path=p("~WRL0001.tmp")))
    run(gate, clock, 10)
    assert kinds(out) == [(C, "thesis.docx"), (M, "thesis.docx")]
    assert out[1].temp_path == p("~WRL0001.tmp")
    assert gate.stats.replace_saves == 1


def test_replace_save_of_file_from_before_magnet_started(
    gate: StabilityGate, clock: FakeClock, disk: FakeDisk, out: list[FileObservation]
) -> None:
    gate.submit(ob(T0, D, "old.xlsx"))  # never seen before, but it existed
    disk.write("old.xlsx", 3, 3)
    gate.submit(ob(T0 + 20, C, "old.xlsx"))
    run(gate, clock, 10)
    assert kinds(out) == [(M, "old.xlsx")]


def test_delete_of_known_file_reported_after_hold(
    gate: StabilityGate, clock: FakeClock, disk: FakeDisk, out: list[FileObservation]
) -> None:
    disk.write("a.pdf", 1, 1)
    gate.submit(ob(T0, C, "a.pdf"))
    run(gate, clock, 3)
    del disk.files[p("a.pdf")]
    gate.submit(ob(T0 + 10 * SEC, D, "a.pdf"))
    run(gate, clock, 4)
    assert kinds(out) == [(C, "a.pdf")]  # still holding the delete
    run(gate, clock, 1)
    assert kinds(out) == [(C, "a.pdf"), (D, "a.pdf")]


def test_delete_of_unknown_file_still_reported(
    gate: StabilityGate, clock: FakeClock, out: list[FileObservation]
) -> None:
    gate.submit(ob(T0, D, "from-yesterday.png"))
    run(gate, clock, 5)
    assert kinds(out) == [(D, "from-yesterday.png")]


def test_short_lived_file_leaves_nothing(
    gate: StabilityGate, clock: FakeClock, disk: FakeDisk, out: list[FileObservation]
) -> None:
    disk.write("~$report.docx", 1, 1)  # Office lock file
    gate.submit(ob(T0, C, "~$report.docx"))
    run(gate, clock, 1)
    del disk.files[p("~$report.docx")]
    gate.submit(ob(T0 + SEC, D, "~$report.docx"))
    run(gate, clock, 10)
    assert out == []
    assert gate.stats.vanished == 1


def test_new_file_deleted_and_recreated_stays_new(
    gate: StabilityGate, clock: FakeClock, disk: FakeDisk, out: list[FileObservation]
) -> None:
    disk.write("draft.txt", 1, 1)
    gate.submit(ob(T0, C, "draft.txt"))
    gate.submit(ob(T0 + 100, D, "draft.txt"))
    gate.submit(ob(T0 + 200, C, "draft.txt"))
    run(gate, clock, 6)
    assert kinds(out) == [(C, "draft.txt")]


def test_file_gone_without_delete_event_is_dropped_eventually(
    gate: StabilityGate, clock: FakeClock, out: list[FileObservation]
) -> None:
    gate.submit(ob(T0, C, "ghost.txt"))  # stat never finds it; no delete event comes
    run(gate, clock, 61)
    assert out == [] and gate.waiting_paths() == []
    assert gate.stats.vanished == 1


# ------------------------------------------------------------------ downloads and renames


def test_firefox_placeholder_held_until_download_completes(
    gate: StabilityGate, clock: FakeClock, disk: FakeDisk, out: list[FileObservation]
) -> None:
    disk.write("report.pdf", 0, 1)  # empty placeholder: perfectly "stable"
    disk.pending.add(p("report.pdf"))  # tracker says: a .part is still downloading
    gate.submit(ob(T0, C, "report.pdf"))
    run(gate, clock, 30)
    assert out == []  # never recorded as an empty file
    disk.pending.clear()
    disk.write("report.pdf", 100_000, 2)
    gate.submit(ob(T0 + 5, C, "report.pdf", temp_path=p("report.pdf.part")))
    run(gate, clock, 3)
    assert kinds(out) == [(C, "report.pdf")]
    assert out[0].temp_path == p("report.pdf.part")
    assert out[0].ts == T0


def test_rename_while_waiting_follows_the_file(
    gate: StabilityGate, clock: FakeClock, disk: FakeDisk, out: list[FileObservation]
) -> None:
    disk.write("New Text Document.txt", 0, 1)
    gate.submit(ob(T0, C, "New Text Document.txt"))
    disk.files[p("ideas.txt")] = disk.files.pop(p("New Text Document.txt"))
    gate.submit(ob(T0 + 500, MV, "New Text Document.txt", "ideas.txt"))
    run(gate, clock, 3)
    assert kinds(out) == [(C, "ideas.txt")]
    assert out[0].ts == T0


def test_rename_of_released_file_passes_through_once(
    gate: StabilityGate, clock: FakeClock, disk: FakeDisk, out: list[FileObservation]
) -> None:
    disk.write("a.txt", 1, 1)
    gate.submit(ob(T0, C, "a.txt"))
    run(gate, clock, 3)
    move = ob(T0 + 10 * SEC, MV, "a.txt", "b.txt")
    gate.submit(move)
    gate.submit(move)  # duplicate notification
    assert kinds(out) == [(C, "a.txt"), (MV, "a.txt")]
    assert out[1].dest_path == p("b.txt")


def test_burst_passes_straight_through(gate: StabilityGate, out: list[FileObservation]) -> None:
    burst = FileObservation(T0, B, p("extracted"), ROOT, count=500)
    gate.submit(burst)
    assert out == [burst]


# ------------------------------------------------------------------ shutdown, settings, real stat


def test_flush_releases_waiting_and_real_deletes(
    gate: StabilityGate, clock: FakeClock, disk: FakeDisk, out: list[FileObservation]
) -> None:
    disk.write("keep.txt", 1, 1)
    gate.submit(ob(T0, C, "keep.txt"))
    run(gate, clock, 3)
    gate.submit(ob(T0 + 10, C, "half.txt"))
    gate.submit(ob(T0 + 20, D, "keep.txt"))
    gate.flush()
    assert sorted(kinds(out)) == sorted([(C, "keep.txt"), (C, "half.txt"), (D, "keep.txt")])


def test_bad_checks_rejected(clock: FakeClock) -> None:
    with pytest.raises(ValueError):
        StabilityGate(print, clock, checks=0)


def test_settings() -> None:
    s = load_settings()
    assert (s.stability_checks, s.stability_interval_s, s.dedup_window_s) == (3, 1.0, 2.0)
    with pytest.raises(ConfigError):
        load_settings(stability_checks=0)


def test_os_stat(tmp_path: object) -> None:
    from pathlib import Path

    f = Path(str(tmp_path)) / "x.bin"
    f.write_bytes(b"12345")
    st = os_stat(str(f))
    assert st is not None and st[0] == 5
    assert os_stat(str(f) + ".missing") is None
