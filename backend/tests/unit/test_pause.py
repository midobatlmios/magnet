"""M1.4: pause / resume — nothing recorded while paused; timed pauses expire."""

from __future__ import annotations

import argparse
import io
import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from magnet.cli import main, parse_duration
from magnet.collectors.context_sink import ContextSink
from magnet.core.clock import FakeClock
from magnet.core.observations import ContextEvent, WindowObservation
from magnet.database.models import ContextLogRow
from magnet.database.write_queue import WriteQueue
from magnet.privacy.exclusions import ExclusionSet
from magnet.privacy.pause import PauseControl
from magnet.privacy.redaction import PrivacyFilter

HOUR = 3_600_000
T0 = 1_800_000_000_000


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(T0)


@pytest.fixture
def control(tmp_path: Path, clock: FakeClock) -> PauseControl:
    return PauseControl(tmp_path, clock)


# ------------------------------------------------------------------ PauseControl


def test_not_paused_by_default(control: PauseControl) -> None:
    assert not control.is_paused()
    assert not control.path.exists()


def test_pause_until_resumed(control: PauseControl, clock: FakeClock) -> None:
    status = control.pause()
    assert status.paused and status.until is None and status.since == T0
    clock.advance(30 * 24 * HOUR)
    assert control.is_paused()  # indefinite pause never expires on its own
    assert control.resume() is True
    assert not control.is_paused()
    assert control.resume() is False  # resuming twice is harmless


def test_timed_pause_expires(control: PauseControl, clock: FakeClock) -> None:
    control.pause(HOUR)
    clock.advance(HOUR - 1)
    assert control.is_paused()
    assert control.status().remaining_ms(clock.now_ms()) == 1
    clock.advance(1)
    assert not control.is_paused()


def test_state_shared_between_instances(tmp_path: Path, clock: FakeClock) -> None:
    """The CLI and the engine are different processes; they share only the file."""
    PauseControl(tmp_path, clock).pause(HOUR)
    assert PauseControl(tmp_path, clock).is_paused()
    PauseControl(tmp_path, clock).resume()
    assert not PauseControl(tmp_path, clock).is_paused()


def test_repause_replaces_previous(control: PauseControl, clock: FakeClock) -> None:
    control.pause(HOUR)
    control.pause()  # now indefinite
    clock.advance(2 * HOUR)
    assert control.is_paused()


@pytest.mark.parametrize("content", ["{not json", '{"since": "x", "until": null}', "{}", ""])
def test_corrupt_file_fails_closed(control: PauseControl, content: str) -> None:
    control.path.write_text(content, encoding="utf-8")
    status = control.status()
    assert status.paused and status.corrupt
    control.resume()  # resume still clears it
    assert not control.is_paused()


def test_write_is_atomic_and_leaves_no_temp_files(control: PauseControl) -> None:
    control.pause(HOUR)
    assert json.loads(control.path.read_text("utf-8")) == {"since": T0, "until": T0 + HOUR}
    assert list(control.path.parent.glob("*.tmp")) == []


def test_bad_duration_rejected(control: PauseControl) -> None:
    with pytest.raises(ValueError):
        control.pause(0)


# ------------------------------------------------------------------ sink gating


@pytest.fixture
def sink(engine: Engine, control: PauseControl, clock: FakeClock) -> Iterator[ContextSink]:
    q = WriteQueue(engine).start()
    yield ContextSink(q, PrivacyFilter(ExclusionSet()), control, clock)
    q.stop()


def window(ts: int) -> WindowObservation:
    return WindowObservation(
        ts=ts,
        event=ContextEvent.FOREGROUND,
        process_name="Code.exe",
        window_title="secret-while-paused - Visual Studio Code",
    )


def stored(engine: Engine) -> list[tuple[ContextEvent, str | None]]:
    with Session(engine) as s:
        return [
            (r.event, r.window_title)
            for r in s.scalars(select(ContextLogRow).order_by(ContextLogRow.id))
        ]


def drain(sink: ContextSink) -> None:
    sink._queue.call(lambda _s: None)  # barrier


def test_nothing_recorded_while_paused(
    sink: ContextSink, control: PauseControl, clock: FakeClock, engine: Engine
) -> None:
    control.pause()
    for _ in range(5):
        assert sink.record(window(clock.advance(1_000))) is None
    drain(sink)
    rows = stored(engine)
    assert rows == [(ContextEvent.PAUSED, None)]  # only the bare marker
    assert all(t is None or "secret" not in t for _, t in rows)


def test_markers_and_recording_resume_after_timed_pause(
    sink: ContextSink, control: PauseControl, clock: FakeClock, engine: Engine
) -> None:
    sink.record(window(clock.now_ms()))  # recorded
    control.pause(HOUR)
    assert sink.record(window(clock.advance(1_000))) is None  # dropped
    clock.advance(HOUR)  # pause expires on its own
    assert sink.record(window(clock.now_ms())) is not None
    drain(sink)
    assert [e for e, _ in stored(engine)] == [
        ContextEvent.FOREGROUND,
        ContextEvent.PAUSED,
        ContextEvent.UNPAUSED,
        ContextEvent.FOREGROUND,
    ]


def test_tick_notices_pause_without_activity(
    sink: ContextSink, control: PauseControl, engine: Engine
) -> None:
    control.pause()
    assert sink.check_pause() is True
    assert sink.check_pause() is True  # no duplicate marker
    control.resume()
    assert sink.check_pause() is False
    drain(sink)
    assert [e for e, _ in stored(engine)] == [ContextEvent.PAUSED, ContextEvent.UNPAUSED]


def test_sink_without_pause_control_always_records(engine: Engine) -> None:
    with WriteQueue(engine) as q:
        s = ContextSink(q, PrivacyFilter(ExclusionSet()))
        assert s.check_pause() is False
        assert s.record(window(1)) is not None


def test_pause_requires_clock(engine: Engine, control: PauseControl) -> None:
    with pytest.raises(ValueError):
        ContextSink(WriteQueue(engine), PrivacyFilter(ExclusionSet()), control)


# ------------------------------------------------------------------ CLI


@pytest.mark.parametrize(
    ("text", "ms"),
    [("90s", 90_000), ("30m", 1_800_000), ("1h", HOUR), ("1h30m", 5_400_000), ("2d", 48 * HOUR)],
)
def test_parse_duration(text: str, ms: int) -> None:
    assert parse_duration(text) == ms


@pytest.mark.parametrize("text", ["", "1x", "h", "0m", "8d", "1.5h", "-1h"])
def test_parse_duration_rejects(text: str) -> None:
    with pytest.raises(argparse.ArgumentTypeError):
        parse_duration(text)


def run(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    return main(list(argv), out=out, err=io.StringIO()), out.getvalue()


def test_cli_pause_and_resume(isolated_env: Path) -> None:
    pause_file = isolated_env / "Magnet" / "pause.json"
    code, out = run("pause")
    assert code == 0 and "until you run: magnet resume" in out
    assert json.loads(pause_file.read_text("utf-8"))["until"] is None

    code, out = run("resume")
    assert code == 0 and out.strip() == "Recording resumed"
    assert not pause_file.exists()
    assert run("resume")[1].strip() == "Recording was not paused"


def test_cli_timed_pause(isolated_env: Path) -> None:
    code, out = run("pause", "--for", "1h")
    assert code == 0 and out.startswith("Recording paused until 20")
    data = json.loads((isolated_env / "Magnet" / "pause.json").read_text("utf-8"))
    assert data["until"] - data["since"] == HOUR


def test_cli_pause_works_while_engine_holds_db_lock(isolated_env: Path) -> None:
    """Pause must work while the engine runs — it never touches the database."""
    from magnet.database.lock import WriteLock

    with WriteLock(isolated_env / "Magnet"):
        assert run("pause", "--for", "10m")[0] == 0
        assert run("resume")[0] == 0


def test_cli_bad_duration_is_usage_error() -> None:
    with pytest.raises(SystemExit) as exc:
        main(["pause", "--for", "soon"], out=io.StringIO(), err=io.StringIO())
    assert exc.value.code == 2
