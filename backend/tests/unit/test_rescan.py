"""M1.14: rescan finds what the watcher missed (overflow, bursts, pauses)."""

from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

import pytest

from magnet.collectors.rescan import (
    Rescanner,
    SnapshotKnownFiles,
    diff,
    differences,
    scan_tree,
)
from magnet.core.background import lower_thread_priority
from magnet.core.clock import FakeClock, SystemClock
from magnet.core.config import load_settings
from magnet.core.errors import ConfigError
from magnet.core.observations import FileEventKind, FileObservation
from magnet.privacy.exclusions import EXTENSION, PATH, ExclusionRule, ExclusionSet
from magnet.privacy.redaction import PrivacyFilter

C, M, D = FileEventKind.CREATED, FileEventKind.MODIFIED, FileEventKind.DELETED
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


def snapshot(root: Path) -> SnapshotKnownFiles:
    """What Magnet would have recorded if it had seen everything up to now."""
    return SnapshotKnownFiles(dict(scan_tree(str(root))))


# ------------------------------------------------------------------ scan_tree


def test_scan_tree_filters_like_the_watcher(root: Path) -> None:
    keep = [
        write(root / "a.pdf"),
        write(root / "project" / "src" / "app.ts"),
        write(root / "Technique Résistances Maroc" / "plan.png"),
        write(root / "build-notes.md"),
    ]
    write(root / "project" / "node_modules" / "react" / "index.js")
    write(root / "project" / "vendor" / "laravel" / "Kernel.php")
    write(root / "project" / ".git" / "HEAD")
    write(root / "desktop.ini")
    write(root / "movie.mkv.part")  # download in progress
    write(root / "Unconfirmed 1.crdownload")
    found = scan_tree(str(root))
    assert sorted(found) == sorted(str(p) for p in keep)
    size, mtime = found[str(keep[0])]
    assert size == 1 and mtime == keep[0].stat().st_mtime_ns


def test_scan_tree_enters_only_allowed_folders(root: Path) -> None:
    keep = write(root / "app" / "routes.php")
    write(root / "app" / "storage" / "logs" / "a.log")
    asked: list[str] = []

    def enter(folder: str) -> bool:
        asked.append(folder)
        return not folder.endswith("storage")

    assert list(scan_tree(str(root), enter=enter)) == [str(keep)]
    assert asked == [str(root), str(root / "app"), str(root / "app" / "storage")]  # never "logs"
    assert scan_tree(str(root / "app" / "storage"), enter=enter) == {}  # nor asked for by name


def test_scan_tree_missing_folder_is_empty(tmp_path: Path) -> None:
    assert scan_tree(str(tmp_path / "nope")) == {}


@pytest.mark.skipif(sys.platform != "win32", reason="junctions are Windows-only")
def test_scan_tree_does_not_follow_junctions(root: Path, tmp_path: Path) -> None:
    import _winapi

    outside = tmp_path / "Elsewhere"
    write(outside / "secret.txt")
    _winapi.CreateJunction(str(outside), str(root / "link"))
    assert (root / "link" / "secret.txt").exists()  # the junction really works
    assert scan_tree(str(root)) == {}  # ...but the rescan does not walk through it


# ------------------------------------------------------------------ diff


def test_diff_created_modified_deleted() -> None:
    known = {r"C:\D\same.txt": (1, 1), r"C:\D\changed.txt": (1, 1), r"C:\D\gone.txt": (1, 1)}
    disk = {r"C:\D\same.txt": (1, 1), r"C:\D\changed.txt": (2, 5), r"C:\D\new.txt": (3, 3)}
    out = diff(r"C:\D", disk, known, T0, r"C:\D")
    assert [(o.kind, Path(o.path).name) for o in out] == [
        (M, "changed.txt"),
        (D, "gone.txt"),
        (C, "new.txt"),
    ]
    assert all(o.source == "rescan" and o.ts == T0 and o.root == r"C:\D" for o in out)


def test_diff_ignores_case_differences() -> None:
    out = diff(r"C:\D", {r"C:\D\Report.PDF": (1, 1)}, {r"c:\d\report.pdf": (1, 1)}, T0, r"C:\D")
    assert out == []


# ------------------------------------------------------------------ the scenarios that matter


def test_finds_changes_made_while_nobody_listened(root: Path) -> None:
    """Overflow / pause / outage: the disk moved on, the record didn't."""
    keep = write(root / "keep.txt", b"same")
    edit = write(root / "notes.md", b"v1")
    gone = write(root / "old.pdf")
    known = snapshot(root)

    # ... events lost from here on ...
    time.sleep(0.02)
    edit.write_bytes(b"v2 - longer now")
    gone.unlink()
    write(root / "Client" / "brief.docx")
    write(root / "shot.png")

    out: list[FileObservation] = []
    r = Rescanner([root], known, out.append, FakeClock(T0))
    r.request(str(root))
    assert r.run_pending() == 4
    got = sorted((o.kind.value, Path(o.path).name) for o in out)
    assert got == [
        ("created", "brief.docx"),
        ("created", "shot.png"),
        ("deleted", "old.pdf"),
        ("modified", "notes.md"),
    ]
    assert keep.exists()  # untouched files produce nothing


def test_nothing_missed_means_nothing_emitted(root: Path) -> None:
    write(root / "a.txt")
    write(root / "sub" / "b.txt")
    out: list[FileObservation] = []
    r = Rescanner([root], snapshot(root), out.append, FakeClock(T0))
    r.request_all()
    assert r.run_pending() == 0 and out == []
    assert r.stats.scans == 1


def test_subtree_rescan_after_burst(root: Path) -> None:
    known = snapshot(root)
    for i in range(300):  # an unzip: the watcher collapsed it into one burst
        write(root / "extracted" / f"f{i:03}.txt")
    write(root / "elsewhere.txt")  # outside the subtree: not this scan's business
    out: list[FileObservation] = []
    r = Rescanner([root], known, out.append, FakeClock(T0))
    r.request(str(root / "extracted"))
    r.run_pending()
    assert len(out) == 300
    assert all(o.kind is C and o.root == str(root) for o in out)


def test_what_is_excluded_is_neither_new_nor_gone(root: Path) -> None:
    storage = root / "app" / "storage"
    earlier = [write(storage / "kept.pdf"), write(storage / "removed.pdf"), write(root / "a.kdbx")]
    known = snapshot(root)  # recorded before the user excluded them
    earlier[1].unlink()
    earlier[2].unlink()
    write(storage / "cache" / "1.php")
    write(root / "b.kdbx")
    write(root / "app" / "routes.php")
    folder, kind = ExclusionRule(PATH, str(storage)), ExclusionRule(EXTENSION, ".kdbx")
    privacy = PrivacyFilter(ExclusionSet.from_rules([folder, kind]))
    out: list[FileObservation] = []
    r = Rescanner([root], known, out.append, FakeClock(T0), privacy=privacy)

    r.request_all()
    r.request(str(storage))  # e.g. after a burst in it
    assert r.run_pending() == 1
    assert [(o.kind, Path(o.path).name) for o in out] == [(C, "routes.php")]

    # The user can take an exclusion back at any time: the next scan knows it.
    privacy.update(ExclusionSet.from_rules([kind]))
    out.clear()
    r.request(str(storage))
    r.run_pending()
    assert sorted((o.kind.value, Path(o.path).name) for o in out) == [
        ("created", "1.php"),
        ("deleted", "removed.pdf"),
    ]


# ------------------------------------------------------------------ requests


def test_requests_are_deduplicated(root: Path) -> None:
    r = Rescanner([root], SnapshotKnownFiles(), lambda _o: None, FakeClock(T0))
    sub = str(root / "project")
    r.request(sub)
    r.request(sub)
    assert r.pending() == [sub]
    r.request(str(root))  # wider request replaces the narrower one
    assert r.pending() == [str(root)]
    r.request(str(root / "other"))  # already covered
    assert r.pending() == [str(root)]


def test_events_lost_requests_root(root: Path) -> None:
    r = Rescanner([root], SnapshotKnownFiles(), lambda _o: None, FakeClock(T0))
    r.on_events_lost(str(root))
    assert r.pending() == [str(root)] and r.stats.overflows == 1


def test_errors_counted_not_raised(root: Path) -> None:
    class Broken:
        def known_under(self, folder: str) -> dict[str, tuple[int, int]]:
            raise RuntimeError("db down")

    write(root / "a.txt")
    r = Rescanner([root], Broken(), lambda _o: None, FakeClock(T0))
    r.request_all()
    assert r.run_pending() == 0 and r.stats.errors == 1

    def bad_emit(_o: FileObservation) -> None:
        raise RuntimeError("queue stopped")

    r2 = Rescanner([root], SnapshotKnownFiles(), bad_emit, FakeClock(T0))
    r2.request_all()
    r2.run_pending()
    assert r2.stats.errors == 1


# ------------------------------------------------------------------ thread


def test_thread_runs_requests_and_periodic_full_scans(root: Path) -> None:
    out: list[FileObservation] = []
    lock = threading.Lock()

    def emit(o: FileObservation) -> None:
        with lock:
            out.append(o)

    def names() -> set[str]:  # a file is reported at each scan until it is recorded
        with lock:
            return {Path(o.path).name for o in out}

    known = SnapshotKnownFiles()
    r = Rescanner([root], known, emit, SystemClock(), interval_s=0.3).start()
    try:
        write(root / "a.txt")
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not out:
            time.sleep(0.05)  # no request made: the periodic full scan must find it
        assert names() == {"a.txt"}
        known.files.update(scan_tree(str(root)))  # now it's "recorded"
        write(root / "b.txt")
        r.request(str(root))  # an explicit request is served promptly
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and "b.txt" not in names():
            time.sleep(0.05)
        assert names() == {"a.txt", "b.txt"}
    finally:
        r.stop()
    assert not r.is_alive


@pytest.mark.windows
def test_background_priority_applies() -> None:
    result: list[bool] = []
    t = threading.Thread(target=lambda: result.append(lower_thread_priority()))
    t.start()
    t.join()
    assert result == [True]


def test_setting() -> None:
    assert load_settings().rescan_interval_s == 900.0
    with pytest.raises(ConfigError):
        load_settings(rescan_interval_s=5)


def test_os_scandir_used_not_open(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Rescans never open files: only directory listings and their metadata."""
    write(root / "a.txt")

    def no_open(*_a: object, **_k: object) -> None:
        raise AssertionError("rescan must not open files")

    monkeypatch.setattr(os, "open", no_open)
    assert len(scan_tree(str(root))) == 1


def test_a_folder_that_is_skipped_now_is_not_reported_as_gone(tmp_path: Path) -> None:
    from magnet.collectors.rescan import differences

    root = str(tmp_path)
    old = SnapshotKnownFiles(
        {rf"{root}\app\test-results\trace.json": (1, 1), rf"{root}\app\gone.txt": (1, 1)}
    )
    found = differences(root, old, 1, root)
    assert [(o.kind.value, Path(o.path).name) for o in found] == [("deleted", "gone.txt")]


# ------------------------------------------------------------------ outside the watched folders


def test_files_followed_into_a_project_folder_are_checked(root: Path, tmp_path: Path) -> None:
    """Nobody watches that folder, so only this check notices that a file has left it."""
    project = tmp_path / "work" / "atlas"
    stays, leaves = write(project / "stays.pdf"), write(project / "leaves.pdf")
    private = write(project / "private" / "x.pdf")
    watched = write(root / "site" / "page.html")
    known = snapshot(tmp_path)
    for path in (leaves, private, watched):
        path.unlink()
    out: list[FileObservation] = []
    rescanner = Rescanner(
        [root],
        known,
        out.append,
        FakeClock(T0),
        privacy=PrivacyFilter(
            ExclusionSet.from_rules([ExclusionRule(PATH, str(project / "private"))])
        ),
        # One project above the watched folder, one in it, one on a drive that is not there
        followed=lambda: [str(tmp_path), str(project), str(root / "site"), r"?:\atlas"],
    )
    assert rescanner.check_followed() == 1
    assert out == [FileObservation(T0, D, str(leaves), str(project), source="rescan")]
    assert stays.exists() and rescanner.stats.found == 1


def test_a_failing_check_of_followed_files_is_reported(root: Path) -> None:
    def broken() -> list[str]:
        raise RuntimeError("database is closed")

    rescanner = Rescanner(
        [root], SnapshotKnownFiles(), lambda _o: None, FakeClock(T0), followed=broken
    )
    assert rescanner.check_followed() == 0
    assert rescanner.stats.last_error == "RuntimeError: database is closed"


def test_a_full_rescan_also_checks_followed_files(root: Path, tmp_path: Path) -> None:
    gone = tmp_path / "work" / "gone.pdf"
    known = SnapshotKnownFiles({str(gone): (1, 1)})
    out: list[FileObservation] = []
    rescanner = Rescanner(
        [root],
        known,
        out.append,
        SystemClock(),
        interval_s=0.05,
        followed=lambda: [str(gone.parent)],
    ).start()
    try:
        end = time.monotonic() + 10
        while not out and time.monotonic() < end:
            time.sleep(0.02)
    finally:
        rescanner.stop()
    assert out and out[0].path == str(gone)


# ------------------------------------------------------------------ not seen is not gone (M6.2)


def test_a_drive_that_is_not_connected_loses_nothing(tmp_path: Path) -> None:
    known = SnapshotKnownFiles({r"?:\\Photos\\a.jpg": (1, 1)})
    assert differences(r"?:\\Photos", known, T0, r"?:\\Photos") == []


def test_what_windows_does_not_show_is_not_gone(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    closed, seen = write(root / "closed" / "deep" / "a.txt"), write(root / "open" / "b.txt")
    known = snapshot(root)
    seen.unlink()
    real = os.scandir

    def scandir(path: str) -> object:
        if Path(path).name == "closed":
            raise PermissionError(13, "Access is denied")
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)
    out = differences(str(root), known, T0, str(root))
    assert [(o.kind, o.path) for o in out] == [(D, str(seen))]
    assert closed.exists()


def test_missing_files_that_are_back_are_reported(root: Path, tmp_path: Path) -> None:
    out: list[FileObservation] = []
    here, there = str(root / "sub" / "a.pdf"), str(tmp_path / "work" / "b.pdf")
    rescanner = Rescanner(
        [root], SnapshotKnownFiles(), out.append, FakeClock(T0), lost=lambda: [here, there]
    )
    assert rescanner.find_lost() == 2
    assert out == [
        FileObservation(T0, C, here, str(root), source="reconcile"),
        FileObservation(T0, C, there, there, source="reconcile"),
    ]


def test_missing_files_are_looked_for_at_the_start(root: Path) -> None:
    calls: list[int] = []

    def lost() -> list[str]:
        calls.append(1)
        raise RuntimeError("locked")

    rescanner = Rescanner(
        [root], SnapshotKnownFiles(), lambda _o: None, SystemClock(), interval_s=0.05, lost=lost
    ).start()
    try:
        end = time.monotonic() + 10
        while rescanner.stats.scans < 3 and time.monotonic() < end:
            time.sleep(0.02)
    finally:
        rescanner.stop()
    assert calls == [1]  # once, and then only after a day
    assert rescanner.stats.last_error == "RuntimeError: locked"
