"""Files that somebody is reading while they are replaced (Windows refuses that)."""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from magnet.core import files
from magnet.core.clock import FakeClock
from magnet.engine import health
from magnet.engine.engine import EngineParts
from magnet.privacy.pause import PauseControl


def test_it_waits_for_a_reader(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(files, "WAIT_S", 0)
    left = [PermissionError(), PermissionError()]

    def action() -> str:
        if left:
            raise left.pop()
        return "done"

    assert files.when_free(action) == "done"


def test_it_gives_up_in_the_end(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(files, "WAIT_S", 0)
    calls: list[int] = []

    def action() -> None:
        calls.append(1)
        raise PermissionError("still open")

    with pytest.raises(PermissionError):
        files.when_free(action)
    assert len(calls) == files.TRIES


def test_pause_and_status_while_somebody_reads(tmp_path: Path) -> None:
    pause = PauseControl(tmp_path, FakeClock())
    pause.pause(None)
    health.write_status(tmp_path, {"n": 0})
    opened, close = threading.Event(), threading.Event()

    def read() -> None:
        with pause.path.open() as a, health.status_path(tmp_path).open() as b:
            a.read()
            b.read()
            opened.set()
            close.wait(5)
            time.sleep(0.05)

    reader = threading.Thread(target=read)
    reader.start()
    assert opened.wait(5)
    close.set()
    health.write_status(tmp_path, {"n": 1})
    assert pause.resume()
    reader.join(5)
    assert health.read_status(tmp_path) == {"n": 1}
    assert not pause.is_paused()


def test_a_part_whose_health_cannot_be_read_counts_as_stopped() -> None:
    def broken() -> dict[str, object]:
        raise OSError("gone")

    parts = EngineParts()
    parts.companions["web"] = broken
    state = health.snapshot(parts, now_ms=1, started_at_ms=1, stopped=False)
    assert state["components"]["web"] == {"alive": False, "last_error": "OSError"}
