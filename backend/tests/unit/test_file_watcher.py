"""M1.9: file event processing with a fake clock (no disk)."""

from __future__ import annotations

from pathlib import PureWindowsPath

import pytest

from magnet.collectors.file_watcher import FileEventProcessor
from magnet.core.clock import FakeClock
from magnet.core.observations import FileEventKind, FileObservation

ROOT = r"C:\Users\PC\Desktop"
DL = r"C:\Users\PC\Downloads"
T0 = 1_800_000_000_000
WINDOW = 2_000

C, M, D, MV, B = (
    FileEventKind.CREATED,
    FileEventKind.MODIFIED,
    FileEventKind.DELETED,
    FileEventKind.MOVED,
    FileEventKind.BURST,
)


def p(*parts: str) -> str:
    return str(PureWindowsPath(ROOT, *parts))


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(T0)


@pytest.fixture
def out() -> list[FileObservation]:
    return []


@pytest.fixture
def rescans() -> list[str]:
    return []


@pytest.fixture
def proc(clock: FakeClock, out: list[FileObservation], rescans: list[str]) -> FileEventProcessor:
    return FileEventProcessor(
        [ROOT, DL], out.append, clock, window_ms=WINDOW, request_rescan=rescans.append
    )


def settle(proc: FileEventProcessor, clock: FakeClock) -> None:
    clock.advance(WINDOW)
    proc.flush()


# ------------------------------------------------------------------ basic events


@pytest.mark.parametrize("kind", [C, M, D])
def test_event_held_then_emitted_with_arrival_time(
    proc: FileEventProcessor, clock: FakeClock, out: list[FileObservation], kind: FileEventKind
) -> None:
    proc.handle(kind, p("notes.txt"))
    proc.flush()
    assert out == []  # held for the burst window
    settle(proc, clock)
    assert out == [FileObservation(T0, kind, p("notes.txt"), ROOT)]


def test_rename_within_root(
    proc: FileEventProcessor, clock: FakeClock, out: list[FileObservation]
) -> None:
    proc.handle(MV, p("a.txt"), p("b.txt"))
    settle(proc, clock)
    assert out == [FileObservation(T0, MV, p("a.txt"), ROOT, dest_path=p("b.txt"))]


def test_move_between_watched_roots(
    proc: FileEventProcessor, clock: FakeClock, out: list[FileObservation]
) -> None:
    dest = str(PureWindowsPath(DL, "a.pdf"))
    proc.handle(MV, p("a.pdf"), dest)
    settle(proc, clock)
    assert [(o.kind, o.root, o.dest_path) for o in out] == [(MV, DL, dest)]


def test_moved_out_of_watched_folders_is_a_delete(
    proc: FileEventProcessor, clock: FakeClock, out: list[FileObservation]
) -> None:
    proc.handle(MV, p("a.pdf"), r"D:\Archive\a.pdf")
    settle(proc, clock)
    assert [(o.kind, o.path) for o in out] == [(D, p("a.pdf"))]


def test_moved_in_from_outside_is_a_create(
    proc: FileEventProcessor, clock: FakeClock, out: list[FileObservation]
) -> None:
    proc.handle(MV, r"D:\Elsewhere\a.pdf", p("a.pdf"))
    settle(proc, clock)
    assert [(o.kind, o.path) for o in out] == [(C, p("a.pdf"))]


def test_moved_into_skipped_folder_is_a_delete(
    proc: FileEventProcessor, clock: FakeClock, out: list[FileObservation]
) -> None:
    proc.handle(MV, p("project", "a.js"), p("project", "node_modules", "a.js"))
    settle(proc, clock)
    assert [o.kind for o in out] == [D]


def test_events_keep_order_across_subtrees(
    proc: FileEventProcessor, clock: FakeClock, out: list[FileObservation]
) -> None:
    proc.handle(C, p("project", "a.ts"))
    clock.advance(10)
    proc.handle(C, str(PureWindowsPath(DL, "doc.pdf")))
    clock.advance(10)
    proc.handle(M, p("project", "a.ts"))
    settle(proc, clock)
    assert [o.ts for o in out] == [T0, T0 + 10, T0 + 20]


# ------------------------------------------------------------------ filtering


@pytest.mark.parametrize(
    "path",
    [
        p("project", "node_modules", "react", "index.js"),
        p("project", ".git", "HEAD"),
        p("project", "Node_Modules", "x.js"),  # case-insensitive
        p("shop", "vendor", "laravel", "Kernel.php"),
        p("py", ".venv", "Lib", "site.py"),
        p("py", "src", "__pycache__", "m.cpython-312.pyc"),
        p("app", "dist", "bundle.js"),
        p("desktop.ini"),
        p("Pics", "Thumbs.db"),
        p("project", "node_modules"),  # event on the skipped folder itself
        ROOT,  # the root itself
        r"C:\Windows\Temp\x.tmp",  # outside every root
    ],
)
def test_skipped_paths(
    proc: FileEventProcessor, clock: FakeClock, out: list[FileObservation], path: str
) -> None:
    proc.handle(C, path)
    settle(proc, clock)
    assert out == []
    assert proc.health.skipped == 1


def test_directory_events_skipped(
    proc: FileEventProcessor, clock: FakeClock, out: list[FileObservation]
) -> None:
    proc.handle(C, p("New folder"), is_directory=True)
    settle(proc, clock)
    assert out == []


def test_similar_names_not_skipped(
    proc: FileEventProcessor, clock: FakeClock, out: list[FileObservation]
) -> None:
    proc.handle(C, p("build-notes.md"))  # a file named like a skip dir is fine
    proc.handle(C, p("project", "builder", "a.py"))
    proc.handle(C, p("vendors", "offer.pdf"))
    settle(proc, clock)
    assert len(out) == 3


def test_unicode_paths(
    proc: FileEventProcessor, clock: FakeClock, out: list[FileObservation]
) -> None:
    path = p("Technique Résistances Maroc", "schéma électrique.png")
    proc.handle(C, path)
    settle(proc, clock)
    assert out[0].path == path


# ------------------------------------------------------------------ bursts


def test_500_file_burst_collapses_to_one_observation(
    proc: FileEventProcessor, clock: FakeClock, out: list[FileObservation], rescans: list[str]
) -> None:
    for i in range(500):
        proc.handle(C, p("project", "src", f"f{i}.ts"))
        clock.advance(2)  # 500 events in one second
    proc.flush()
    assert out == [] and rescans == []  # still bursting: nothing yet
    settle(proc, clock)
    assert [(o.kind, o.path, o.count) for o in out] == [(B, p("project"), 500)]
    assert out[0].ts == T0  # stamped at the first event
    assert rescans == [p("project")]  # quiet now: rescan once
    settle(proc, clock)
    assert rescans == [p("project")] and len(out) == 1


def test_burst_ends_when_activity_calms_down_not_only_when_silent(
    proc: FileEventProcessor, clock: FakeClock, out: list[FileObservation], rescans: list[str]
) -> None:
    """Found by the M1.24 footprint run: steady saving beside a burst kept it alive."""
    for i in range(300):  # an archive extracted into the project
        proc.handle(C, p("project", "assets", f"f{i}.js"))
    calm_files: list[str] = []
    for i in range(20):  # then the user keeps working there: 2 saves a second
        clock.advance(500)
        path = p("project", f"note-{i}.md")
        calm_files.append(path)
        proc.handle(C, path)
        proc.flush()
    settle(proc, clock)
    assert [o.kind for o in out].count(B) == 1
    assert rescans == [p("project")]  # rescan picks up what arrived during the burst
    live = [o.path for o in out if o.kind is C]
    # Ended within about two windows; everything after is recorded live, on time.
    assert live == calm_files[len(calm_files) - len(live) :] and len(live) >= 12
    first_live = next(o for o in out if o.kind is C)
    assert first_live.ts <= T0 + 3 * WINDOW


def test_heavy_continuous_stream_stays_one_burst(
    proc: FileEventProcessor, clock: FakeClock, out: list[FileObservation], rescans: list[str]
) -> None:
    for i in range(1000):  # a build writing 50 files a second for 20 s
        proc.handle(C, p("project", "renders", f"o{i}.png"))
        clock.advance(20)
        if i % 10 == 0:
            proc.flush()
    assert out == [] and rescans == []
    settle(proc, clock)
    assert [(o.kind, o.count) for o in out] == [(B, 1000)] and rescans == [p("project")]


def test_burst_in_one_subtree_does_not_hide_others(
    proc: FileEventProcessor, clock: FakeClock, out: list[FileObservation]
) -> None:
    for i in range(200):
        proc.handle(C, p("project", f"f{i}.js"))
    proc.handle(C, str(PureWindowsPath(DL, "invoice.pdf")))
    settle(proc, clock)
    assert sorted((o.kind, o.root) for o in out) == sorted([(C, DL), (B, ROOT)])


def test_threshold_is_more_than_50(
    proc: FileEventProcessor, clock: FakeClock, out: list[FileObservation]
) -> None:
    for i in range(50):
        proc.handle(C, p("a", f"{i}.txt"))
    for i in range(51):
        proc.handle(C, p("b", f"{i}.txt"))
    settle(proc, clock)
    by_kind = [o for o in out if o.kind is C]
    assert len(by_kind) == 50  # "a": exactly 50, not a burst
    assert [(o.path, o.count) for o in out if o.kind is B] == [(p("b"), 51)]


def test_steady_stream_below_rate_is_not_a_burst(
    proc: FileEventProcessor, clock: FakeClock, out: list[FileObservation]
) -> None:
    for i in range(100):  # 100 events over 10 s: 20 per window
        proc.handle(M, p("project", "log.txt"))
        clock.advance(100)
        proc.flush()
        _ = i
    settle(proc, clock)
    assert len(out) == 100 and all(o.kind is M for o in out)


def test_files_directly_in_root_burst_as_root(
    proc: FileEventProcessor, clock: FakeClock, out: list[FileObservation]
) -> None:
    for i in range(60):
        proc.handle(C, p(f"shot{i}.png"))
    settle(proc, clock)
    assert [(o.kind, o.path) for o in out] == [(B, ROOT)]


# ------------------------------------------------------------------ shutdown and errors


def test_flush_all_releases_held_and_requests_rescans(
    proc: FileEventProcessor, out: list[FileObservation], rescans: list[str]
) -> None:
    proc.handle(C, p("one.txt"))
    for i in range(60):
        proc.handle(C, p("project", f"{i}.ts"))
    proc.flush_all()
    assert [o.kind for o in out] == [B, C] or [o.kind for o in out] == [C, B]
    assert rescans == [p("project")]


def test_emit_and_rescan_errors_counted(clock: FakeClock) -> None:
    def broken(_x: object) -> None:
        raise RuntimeError("down")

    proc = FileEventProcessor([ROOT], broken, clock, window_ms=WINDOW, request_rescan=broken)
    proc.handle(C, p("a.txt"))
    for i in range(60):
        proc.handle(C, p("project", f"{i}.ts"))
    settle(proc, clock)
    settle(proc, clock)
    assert proc.health.errors >= 2
