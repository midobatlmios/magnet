"""M1.19 'done when': simulated window state + a new file in Screenshots (real disk).

The real watcher → download tracker → stability gate chain processes the file
seconds after it appears; meanwhile the user switches windows. The context must
be the window in front when the file *arrived*.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from pathlib import Path

from magnet.collectors.downloads import DownloadTracker
from magnet.collectors.file_watcher import FileEventProcessor, FileWatcher
from magnet.collectors.known_folders import WatchedFolder
from magnet.collectors.periodic import PeriodicThread
from magnet.collectors.window_collector import WindowCollector
from magnet.core.clock import SystemClock
from magnet.core.observations import FileObservation
from magnet.files.stability import StabilityGate
from magnet.origin.screenshot import ForegroundHistory, ScreenshotContext, is_screenshot
from tests.fakes import CODE, FIREFOX, FakeWindow, FakeWindowApi


def wait_for(cond: Callable[[], bool], timeout: float = 15.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.05)
    return cond()


def test_screenshot_gets_the_window_in_front_at_arrival(tmp_path: Path) -> None:
    pictures = tmp_path / "Pictures"
    shots = pictures / "Screenshots"
    shots.mkdir(parents=True)
    folders = [
        WatchedFolder("pictures", pictures, "known", True),
        WatchedFolder("screenshots", shots, "known", True),
    ]
    clock = SystemClock()

    # Simulated desktop: VS Code with a project open, then Firefox.
    api = FakeWindowApi(
        windows={
            CODE: FakeWindow(
                11,
                "TaskController.java - smart-task-manager - Visual Studio Code",
                r"C:\VS Code\Code.exe",
            ),
            FIREFOX: FakeWindow(22, "YouTube — Mozilla Firefox", r"C:\Mozilla\firefox.exe"),
        }
    )
    history = ForegroundHistory()
    collector = WindowCollector(api, history.add, clock)
    api.foreground = CODE
    collector.on_foreground(CODE)

    results: list[tuple[FileObservation, ScreenshotContext | None]] = []
    lock = threading.Lock()

    def on_stable(obs: FileObservation) -> None:
        if is_screenshot(obs.path, folders):
            with lock:
                results.append((obs, history.context_at(obs.ts)))

    tracker = DownloadTracker()
    gate = StabilityGate(on_stable, clock, is_pending=tracker.is_pending, interval_ms=300)

    def after_watcher(o: FileObservation) -> None:
        for x in tracker.process(o):
            gate.submit(x)

    proc = FileEventProcessor([pictures], after_watcher, clock, window_ms=500)
    watcher = FileWatcher(proc, [pictures], flush_interval_s=0.05).start()
    ticker = PeriodicThread(gate.tick, 0.05, name="tick").start()
    try:
        time.sleep(0.3)
        shot = shots / "Screenshot 2026-11-28 140322.png"
        shot.write_bytes(b"\x89PNG\r\n\x1a\n" + bytes(5_000))
        time.sleep(0.4)  # the event has arrived; the file is still being held/checked…
        api.foreground = FIREFOX  # …and the user switches to Firefox
        collector.on_foreground(FIREFOX)
        (pictures / "holiday.jpg").write_bytes(b"\xff\xd8\xff\xe0" + bytes(100))  # not a screenshot
        assert wait_for(lambda: len(results) >= 1)
        time.sleep(1.5)
    finally:
        watcher.stop()
        ticker.stop()

    with lock:
        assert len(results) == 1  # holiday.jpg was not treated as a screenshot
        obs, ctx = results[0]
    assert Path(obs.path).name == "Screenshot 2026-11-28 140322.png"
    assert ctx is not None
    assert ctx.window.process_name == "Code.exe"
    assert ctx.window.window_title is not None and "smart-task-manager" in ctx.window.window_title
    assert collector.current is not None and collector.current.process_name == "firefox.exe"
