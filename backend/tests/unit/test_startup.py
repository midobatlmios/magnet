"""M1.15: startup catch-up — first-run baseline, changes while stopped, downloads."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from magnet.collectors.downloads import DownloadTracker
from magnet.collectors.rescan import SnapshotKnownFiles, scan_tree
from magnet.collectors.startup import catch_up, find_temp_downloads
from magnet.core.clock import FakeClock
from magnet.core.observations import FileEventKind, FileObservation
from magnet.database.repositories import engine_state
from magnet.privacy.exclusions import PATH, ExclusionRule, ExclusionSet
from magnet.privacy.redaction import PrivacyFilter

T0 = 1_800_000_000_000


def write(path: Path, data: bytes = b"x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


@pytest.fixture
def root(tmp_path: Path) -> Path:
    r = tmp_path / "Desktop"
    r.mkdir()
    return r


def names(out: list[FileObservation]) -> list[tuple[str, str, str]]:
    return sorted((o.source, o.kind.value, Path(o.path).name) for o in out)


# ------------------------------------------------------------------ first run


def test_first_run_records_everything_as_baseline(root: Path) -> None:
    write(root / "cv.pdf")
    write(root / "project" / "src" / "main.ts")
    write(root / "project" / "node_modules" / "x.js")  # skipped as always
    out: list[FileObservation] = []
    result = catch_up([root], SnapshotKnownFiles(), out.append, FakeClock(T0), last_run_ms=None)
    assert result.first_run and result.baseline == 2
    assert names(out) == [("baseline", "created", "cv.pdf"), ("baseline", "created", "main.ts")]
    assert result.created == 0  # nothing claims to have "arrived while not running"


def test_excluded_folders_are_not_looked_into(root: Path) -> None:
    write(root / "app" / "routes.php")
    write(root / "app" / "storage" / "logs" / "a.log")
    write(root / "app" / "storage" / "b.zip.part")
    write(root / "c.zip.part")
    storage = ExclusionRule(PATH, str(root / "app" / "storage"))
    privacy = PrivacyFilter(ExclusionSet.from_rules([storage]))
    out: list[FileObservation] = []
    result = catch_up(
        [root],
        SnapshotKnownFiles(),
        out.append,
        FakeClock(T0),
        last_run_ms=None,
        tracker=DownloadTracker(),
        privacy=privacy,
    )
    assert names(out) == [("baseline", "created", "routes.php")]
    assert (result.baseline, result.pending_downloads) == (1, 1)


def test_later_run_with_nothing_changed_emits_nothing(root: Path) -> None:
    write(root / "a.txt")
    out: list[FileObservation] = []
    known = SnapshotKnownFiles(dict(scan_tree(str(root))))
    result = catch_up([root], known, out.append, FakeClock(T0), last_run_ms=T0 - 60_000)
    assert out == [] and not result.first_run


def test_changes_while_stopped_are_startup_observations(root: Path) -> None:
    write(root / "keep.txt")
    edited = write(root / "notes.md", b"v1")
    removed = write(root / "old.png")
    known = SnapshotKnownFiles(dict(scan_tree(str(root))))
    # --- engine stopped ---
    time.sleep(0.02)
    edited.write_bytes(b"v2 longer")
    removed.unlink()
    write(root / "Client" / "contract.pdf")
    # --- engine started ---
    out: list[FileObservation] = []
    result = catch_up([root], known, out.append, FakeClock(T0), last_run_ms=T0 - 3_600_000)
    assert names(out) == [
        ("startup", "created", "contract.pdf"),
        ("startup", "deleted", "old.png"),
        ("startup", "modified", "notes.md"),
    ]
    assert (result.created, result.modified, result.deleted) == (1, 1, 1)


def test_several_roots(tmp_path: Path) -> None:
    a, b = tmp_path / "Desktop", tmp_path / "Downloads"
    write(a / "1.txt")
    write(b / "2.pdf")
    out: list[FileObservation] = []
    catch_up([a, b], SnapshotKnownFiles(), out.append, FakeClock(T0), last_run_ms=T0 - 1)
    assert {(Path(o.root).name, Path(o.path).name) for o in out} == {
        ("Desktop", "1.txt"),
        ("Downloads", "2.pdf"),
    }


def test_a_folder_watched_for_the_first_time_is_quiet(tmp_path: Path) -> None:
    old, new = tmp_path / "Desktop", tmp_path / "Work"
    write(old / "arrived while stopped.txt")
    write(new / "years old.pdf")
    edited = write(new / "known.txt", b"v1")
    known = SnapshotKnownFiles(dict(scan_tree(str(new))))  # from when it was watched before
    del known.files[str(new / "years old.pdf")]
    time.sleep(0.02)
    edited.write_bytes(b"v2 longer")
    out: list[FileObservation] = []
    result = catch_up(
        [old, new], known, out.append, FakeClock(T0), last_run_ms=T0 - 1, new_roots=[str(new)]
    )
    assert names(out) == [
        ("baseline", "created", "years old.pdf"),
        ("startup", "created", "arrived while stopped.txt"),
        ("startup", "modified", "known.txt"),
    ]
    assert (result.first_run, result.baseline, result.created, result.modified) == (False, 1, 1, 1)


# ------------------------------------------------------------------ downloads in progress


def test_download_in_progress_at_startup(root: Path) -> None:
    placeholder = write(root / "report.pdf", b"")  # Firefox's empty placeholder
    write(root / "report.pdf.part", b"half")
    tracker = DownloadTracker()
    out: list[FileObservation] = []
    result = catch_up(
        [root], SnapshotKnownFiles(), out.append, FakeClock(T0), last_run_ms=T0 - 1, tracker=tracker
    )
    assert result.pending_downloads == 1
    assert tracker.is_pending(str(placeholder))  # the gate will hold it, not record it empty
    assert [Path(o.path).name for o in out] == ["report.pdf"]  # reported, but pending
    # when the download completes, the tracker produces the real file
    done = tracker.process(
        FileObservation(
            T0 + 5_000,
            FileEventKind.MOVED,
            str(root / "report.pdf.part"),
            str(root),
            dest_path=str(placeholder),
        )
    )
    assert [(o.kind, Path(o.path).name) for o in done] == [(FileEventKind.CREATED, "report.pdf")]


def test_find_temp_downloads_respects_skip_list(root: Path) -> None:
    write(root / "a.zip.crdownload")
    write(root / "sub" / "b.iso.part")
    write(root / "node_modules" / "c.tmp")
    write(root / "normal.txt")
    found = sorted(Path(p).name for p in find_temp_downloads(str(root)))
    assert found == ["a.zip.crdownload", "b.iso.part"]


def test_emit_errors_do_not_stop_catch_up(root: Path) -> None:
    write(root / "a.txt")
    write(root / "b.txt")
    calls = 0

    def flaky(_o: FileObservation) -> None:
        nonlocal calls
        calls += 1
        raise RuntimeError("queue stopped")

    result = catch_up([root], SnapshotKnownFiles(), flaky, FakeClock(T0), last_run_ms=None)
    assert calls == 2 and result.baseline == 2


# ------------------------------------------------------------------ engine_state


def test_engine_state_last_run(engine: Engine) -> None:
    with Session(engine) as s, s.begin():
        assert engine_state.last_run_ms(s) is None  # never ran
        assert not engine_state.stopped_cleanly(s)
        engine_state.record_heartbeat(s, T0)
        assert engine_state.last_run_ms(s) == T0
        assert not engine_state.stopped_cleanly(s)  # heartbeat only = crashed
        engine_state.record_heartbeat(s, T0 + 60_000)
        engine_state.record_clean_stop(s, T0 + 61_000)
        assert engine_state.last_run_ms(s) == T0 + 61_000
        assert engine_state.stopped_cleanly(s)
        engine_state.record_heartbeat(s, T0 + 120_000)  # next run started, then crashed
        assert not engine_state.stopped_cleanly(s)
        assert engine_state.last_run_ms(s) == T0 + 120_000


def test_engine_state_corrupt_value_is_unknown(engine: Engine) -> None:
    with Session(engine) as s, s.begin():
        engine_state.put(s, engine_state.LAST_HEARTBEAT, "not-a-number")
        assert engine_state.last_run_ms(s) is None
