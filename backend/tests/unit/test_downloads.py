"""M1.10: pending downloads — browser event sequences through the tracker."""

from __future__ import annotations

from pathlib import PureWindowsPath

import pytest

from magnet.collectors.downloads import DownloadTracker, final_name_for, is_temp_name
from magnet.collectors.file_watcher import FileEventProcessor
from magnet.core.clock import FakeClock
from magnet.core.observations import FileEventKind, FileObservation

DL = r"C:\Users\PC\Downloads"
T0 = 1_800_000_000_000
C, M, D, MV = (
    FileEventKind.CREATED,
    FileEventKind.MODIFIED,
    FileEventKind.DELETED,
    FileEventKind.MOVED,
)


def p(name: str) -> str:
    return str(PureWindowsPath(DL, name))


def ob(ts: int, kind: FileEventKind, name: str, dest: str | None = None) -> FileObservation:
    return FileObservation(ts, kind, p(name), DL, dest_path=p(dest) if dest else None)


@pytest.fixture
def t() -> DownloadTracker:
    return DownloadTracker(abandon_after_ms=30 * 60_000)


# ------------------------------------------------------------------ names


@pytest.mark.parametrize(
    ("name", "temp"),
    [
        ("report.pdf.part", True),
        ("report.pdf.PART", True),
        ("Unconfirmed 512345.crdownload", True),
        ("setup.exe.partial", True),
        ("x.download", True),
        ("movie.mkv.fdmdownload", True),
        ("~WRL0001.tmp", True),
        ("report.pdf", False),
        ("part.txt", False),
        ("party.pdf", False),
    ],
)
def test_is_temp_name(name: str, temp: bool) -> None:
    assert is_temp_name(p(name)) is temp


def test_final_name_for() -> None:
    assert final_name_for(p("report.pdf.part")) == p("report.pdf")
    assert final_name_for(p("report.pdf")) is None


# ------------------------------------------------------------------ browser sequences


def test_firefox_download_completes(t: DownloadTracker) -> None:
    """Firefox: empty placeholder + .part, writes, then .part replaces the placeholder."""
    seq = [
        ob(T0, C, "report.pdf"),  # placeholder (passes: not yet known as one)
        ob(T0 + 5, C, "report.pdf.part"),
        *[ob(T0 + 1_000 * i, M, "report.pdf.part") for i in range(1, 300)],  # 5 min download
        ob(T0 + 300_000, M, "report.pdf"),  # placeholder touched while pending: swallowed
        ob(T0 + 300_001, D, "report.pdf"),  # placeholder removed: swallowed
        ob(T0 + 300_002, MV, "report.pdf.part", "report.pdf"),
    ]
    out = t.process_all(seq)
    assert [(o.kind, o.path) for o in out] == [(C, p("report.pdf")), (C, p("report.pdf"))]
    final = out[-1]
    assert final.ts == T0 + 5  # the download START, not the completion
    assert final.temp_path == p("report.pdf.part")
    assert t.stats.completed == 1 and t.pending() == []


def test_firefox_placeholder_is_pending_while_downloading(t: DownloadTracker) -> None:
    t.process(ob(T0, C, "report.pdf"))
    t.process(ob(T0 + 5, C, "report.pdf.part"))
    assert t.is_pending(p("report.pdf"))  # the stability stage will hold it
    assert t.is_pending(p("report.pdf.part"))
    assert not t.is_pending(p("other.pdf"))
    t.process(ob(T0 + 9, MV, "report.pdf.part", "report.pdf"))
    assert not t.is_pending(p("report.pdf"))


def test_chromium_rename_chain(t: DownloadTracker) -> None:
    """Chrome/Edge: Unconfirmed N.crdownload -> name.pdf.crdownload -> name.pdf."""
    out = t.process_all(
        [
            ob(T0, C, "Unconfirmed 512345.crdownload"),
            ob(T0 + 100, M, "Unconfirmed 512345.crdownload"),
            ob(T0 + 900, MV, "Unconfirmed 512345.crdownload", "invoice.pdf.crdownload"),
            ob(T0 + 5_000, M, "invoice.pdf.crdownload"),
            ob(T0 + 9_000, MV, "invoice.pdf.crdownload", "invoice.pdf"),
        ]
    )
    assert [(o.kind, o.path, o.ts, o.temp_path) for o in out] == [
        (C, p("invoice.pdf"), T0, p("invoice.pdf.crdownload"))
    ]


def test_cancelled_download_leaves_nothing(t: DownloadTracker) -> None:
    out = t.process_all(
        [
            ob(T0, C, "big.iso.part"),
            ob(T0 + 1_000, M, "big.iso.part"),
            ob(T0 + 2_000, D, "big.iso.part"),
        ]
    )
    assert out == []
    assert t.stats.cancelled == 1 and t.pending() == []


def test_abandoned_part_expires_and_never_surfaces(t: DownloadTracker) -> None:
    """Browser crashed: the .part stays on disk, untouched."""
    assert t.process_all([ob(T0, C, "movie.mkv.part"), ob(T0 + 10, M, "movie.mkv.part")]) == []
    assert t.expire(T0 + 29 * 60_000) == []  # still within 30 min of activity
    [gone] = t.expire(T0 + 31 * 60_000)
    assert gone.temp_path == p("movie.mkv.part")
    assert t.stats.abandoned == 1 and not t.is_pending(p("movie.mkv.part"))


def test_activity_keeps_a_slow_download_alive(t: DownloadTracker) -> None:
    t.process(ob(T0, C, "slow.zip.part"))
    for minute in range(1, 120, 10):
        t.process(ob(T0 + minute * 60_000, M, "slow.zip.part"))
        assert t.expire(T0 + minute * 60_000 + 60_000) == []
    out = t.process(ob(T0 + 121 * 60_000, MV, "slow.zip.part", "slow.zip"))
    assert out[0].ts == T0


def test_completion_of_unknown_temp_uses_rename_time(t: DownloadTracker) -> None:
    """Temp existed before Magnet started: no start time known, so the rename time."""
    [out] = t.process(ob(T0 + 50, MV, "old.pdf.part", "old.pdf"))
    assert (out.kind, out.ts, out.temp_path) == (C, T0 + 50, p("old.pdf.part"))


def test_editor_atomic_save_via_tmp(t: DownloadTracker) -> None:
    """Some apps save to name.tmp then rename: comes out as one created file."""
    out = t.process_all([ob(T0, C, "notes.txt.tmp"), ob(T0 + 3, MV, "notes.txt.tmp", "notes.txt")])
    assert [(o.kind, o.path) for o in out] == [(C, p("notes.txt"))]


def test_real_file_renamed_to_temp_name_is_a_delete(t: DownloadTracker) -> None:
    [out] = t.process(ob(T0, MV, "report.docx", "~WRL0002.tmp"))
    assert (out.kind, out.path, out.dest_path) == (D, p("report.docx"), None)


def test_ordinary_events_pass_through(t: DownloadTracker) -> None:
    seq = [ob(T0, C, "a.png"), ob(T0 + 1, M, "a.png"), ob(T0 + 2, MV, "a.png", "b.png")]
    assert t.process_all(seq) == seq


def test_burst_passes_through(t: DownloadTracker) -> None:
    burst = FileObservation(T0, FileEventKind.BURST, p("extracted"), DL, count=900)
    assert t.process(burst) == [burst]


def test_two_downloads_at_once(t: DownloadTracker) -> None:
    out = t.process_all(
        [
            ob(T0, C, "a.pdf.part"),
            ob(T0 + 10, C, "b.pdf.part"),
            ob(T0 + 500, MV, "b.pdf.part", "b.pdf"),
            ob(T0 + 900, MV, "a.pdf.part", "a.pdf"),
        ]
    )
    assert [(o.path, o.ts) for o in out] == [(p("b.pdf"), T0 + 10), (p("a.pdf"), T0)]


# ------------------------------------------------------------------ with the watcher processor


def test_processor_then_tracker_chain() -> None:
    """Raw watcher events → processor (2 s hold) → tracker: one final file, start time."""
    clock = FakeClock(T0)
    tracker = DownloadTracker()
    final: list[FileObservation] = []
    proc = FileEventProcessor([DL], lambda o: final.extend(tracker.process(o)), clock)
    proc.handle(C, p("Unconfirmed 1.crdownload"))
    start = clock.now_ms()
    for _ in range(20):
        clock.advance(500)
        proc.handle(M, p("Unconfirmed 1.crdownload"))
        proc.flush()
    proc.handle(MV, p("Unconfirmed 1.crdownload"), p("photo.jpg"))
    clock.advance(2_000)
    proc.flush()
    assert [(o.kind, o.path, o.ts) for o in final] == [(C, p("photo.jpg"), start)]
