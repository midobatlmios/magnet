"""The launcher (D19, D60): failed starts are tried again, a crashed engine is started again.
SQLAlchemy runs without its .pyd files."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from magnet import cli, launch
from magnet.launch import AGAIN, CRASHED, EXIT_START_FAILED, START_FAILED, Launcher

HOUR = 3600.0
ACCESS_VIOLATION = 0xC0000005


@dataclass
class Pc:
    """A PC on which time passes only in ``sleep`` and while an engine runs."""

    now: float = 0.0
    slept: list[float] = field(default_factory=list)
    told: list[str] = field(default_factory=list)
    started: list[float] = field(default_factory=list)
    closing: bool = False

    def sleep(self, seconds: float) -> None:
        self.slept.append(round(seconds))
        self.now += seconds

    def run(self, *ends: tuple[int | Exception, float]) -> int:
        """The launcher, with engines that end like this: (exit code, after so many s)."""
        left = list(ends)
        pc = self

        class Engine:
            pid = 4711

            def __init__(self) -> None:
                pc.started.append(pc.now)
                self.code, self.lives = left.pop(0)
                if isinstance(self.code, Exception):
                    raise self.code

            def wait(self) -> int:
                pc.now += self.lives
                assert isinstance(self.code, int)
                return self.code

        code = Launcher(Engine, sleep=self.sleep, clock=lambda: self.now).run()
        assert left == []
        return code


@pytest.fixture(autouse=True)
def pc(monkeypatch: pytest.MonkeyPatch) -> Pc:
    pc = Pc()
    monkeypatch.setattr(launch, "_tell", pc.told.append)
    monkeypatch.setattr(launch, "_windows_is_closing", lambda: pc.closing)
    return pc


def log(msg: str | None = None) -> list[dict[str, object]]:
    lines = launch.read_startup_log(launch.startup_log_path())
    return [e for e in lines if msg in (None, e["msg"])]


# ------------------------------------------------------------------ the launcher


@pytest.mark.parametrize("code", [0, launch.EXIT_ALREADY_RUNNING])
def test_a_clean_stop_is_the_end(pc: Pc, code: int) -> None:
    """ "Exit" in the tray, or another engine that runs already."""
    assert pc.run((code, 5 * HOUR)) == code
    assert (pc.started, pc.slept, pc.told, log()) == ([0.0], [], [], [])


def test_after_a_crash_magnet_starts_again(pc: Pc) -> None:
    path = launch.startup_log_path().with_name(launch.CRASH_LOG)
    path.parent.mkdir(parents=True)
    path.write_text("an older crash\n")

    class Breaks:
        pid = 1

        def wait(self) -> int:
            if not pc.slept:
                with path.open("a") as fh:
                    fh.write('File "magnet/x.py", line 5 in poll\n')
                pc.now += 2 * HOUR
                return ACCESS_VIOLATION
            return 0

    assert Launcher(Breaks, sleep=pc.sleep, clock=lambda: pc.now).run() == 0
    assert pc.slept == [10] and pc.told == []
    crash, again = log()
    assert crash["msg"] == CRASHED and crash["code"] == "0xC0000005" and crash["ran_s"] == 7200
    assert str(crash["detail"]).splitlines() == ['File "magnet/x.py", line 5 in poll']
    assert again["msg"] == AGAIN and again["after"] == "crash"


def test_at_most_three_restarts_in_any_hour(pc: Pc) -> None:
    crash = (ACCESS_VIOLATION, 60.0)
    pc.run(*[crash] * 12, (0, 1.0))
    restarts = pc.started[1:]
    for first in restarts:
        assert sum(first <= t < first + HOUR for t in restarts) <= 3
    assert pc.slept[:4] == [10, 10, 10, HOUR - 3 * 60 - 20]  # an hour after the first restart
    assert len(log(CRASHED)) == len(log(AGAIN)) == 12  # each one is logged
    (text,) = pc.told  # not every hour
    assert "4 times within an hour" in text and "in 57 minutes" in text


def test_told_again_when_it_worked_in_between(pc: Pc) -> None:
    bad_day = [(ACCESS_VIOLATION, 60.0)] * 4
    pc.run(*bad_day, (1, 2 * HOUR), *bad_day, (0, 1.0))
    assert len(pc.told) == 2


def test_now_and_then_a_crash_is_never_too_much(pc: Pc) -> None:
    pc.run(*[(1, 0.5 * HOUR)] * 10, (0, 1.0))
    assert pc.slept == [10] * 10 and pc.told == []


def test_a_failed_start_is_tried_as_long_as_it_takes(pc: Pc) -> None:
    launch._log(START_FAILED, error="ImportError: blocked\nmore", detail="")
    pc.run(*[(EXIT_START_FAILED, 1.0)] * 8, (0, 1.0))
    assert pc.slept == [10, 30, 60, 120, 300, 600, 600, 600]
    (text,) = pc.told
    assert "cannot start" in text and "ImportError: blocked\n" in text and "more\n" not in text
    assert "magnet status" in text and "restore" not in text


def test_failed_starts_and_crashes_are_counted_apart(pc: Pc) -> None:
    failed = (EXIT_START_FAILED, 1.0)
    pc.run(failed, failed, (1, HOUR), failed, failed, (0, 1.0))
    assert pc.slept == [10, 30, 10, 10, 30] and pc.told == []


def test_a_damaged_database_is_told_with_the_way_back(pc: Pc) -> None:
    launch._log(START_FAILED, error="DatabaseError: file is not a database", detail="")
    pc.run(*[(EXIT_START_FAILED, 1.0)] * 3, (0, 1.0))
    assert "damaged" in pc.told[0] and "magnet db restore" in pc.told[0]


def test_windows_cannot_start_the_program(pc: Pc) -> None:
    pc.run((FileNotFoundError("no python"), 0.0), (0, 1.0))
    assert "no python" in str(log(START_FAILED)[0]["error"]) and pc.slept == [10]


def test_the_end_of_the_windows_session_is_no_crash(pc: Pc) -> None:
    pc.closing = True
    assert pc.run((1, HOUR)) == 1
    assert pc.slept == [] and log() == []


def test_no_start_when_windows_closes_meanwhile(pc: Pc) -> None:
    def sleep(_s: float) -> None:
        pc.closing = True

    class Engine:
        pid = 1

        def wait(self) -> int:
            return 1

    assert Launcher(Engine, sleep=sleep, clock=lambda: 0.0).run() == 1
    assert log(AGAIN) == []


def test_a_large_crash_file_starts_anew() -> None:
    path = launch.startup_log_path().with_name(launch.CRASH_LOG)
    path.parent.mkdir(parents=True)
    path.write_bytes(b"x" * 10)
    assert launch._crash_log_size() == 10 and path.exists()
    path.write_bytes(b"x" * (launch._CRASH_LOG_MAX + 1))
    assert launch._crash_log_size() == 0 and not path.exists()


# ------------------------------------------------------------------ the engine's process


@pytest.fixture
def left(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[int]]:
    """As the process that the launcher starts, without ending pytest."""
    import faulthandler

    codes: list[int] = []
    monkeypatch.setattr(sys, "argv", ["magnet", "run"])
    monkeypatch.setenv(launch.ENGINE_ENV, "1")
    monkeypatch.setenv(launch._VENV_ENV, "x")
    monkeypatch.setattr(launch, "_leave", codes.append)
    monkeypatch.setattr(faulthandler, "enable", os.close)  # pytest has its own
    yield codes


def test_a_blocked_import_is_logged(left: list[int], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "magnet.cli", None)  # import raises ImportError
    assert launch.main() == EXIT_START_FAILED and left == [EXIT_START_FAILED]
    (line,) = log()
    assert "magnet.cli" in str(line["error"]) and "Traceback" in str(line["detail"])
    assert not {launch.ENGINE_ENV, launch._VENV_ENV} & set(os.environ)  # nobody inherits them


def test_exit_codes(left: list[int], monkeypatch: pytest.MonkeyPatch) -> None:
    for code in (0, launch.EXIT_ALREADY_RUNNING):
        monkeypatch.setenv(launch.ENGINE_ENV, "1")
        monkeypatch.setattr(cli, "main", lambda code=code, **_: code)
        assert launch.main() == code and left == [] and log() == []

    def refuses(*, out: object, err: object) -> int:
        print("error: no such folder", file=err)  # type: ignore[call-overload]
        return 1

    monkeypatch.setenv(launch.ENGINE_ENV, "1")
    monkeypatch.setattr(cli, "main", refuses)
    assert launch.main() == EXIT_START_FAILED
    assert log()[0]["error"] == "error: no such folder"


# ------------------------------------------------------------------ who is who


def test_who_starts_what(monkeypatch: pytest.MonkeyPatch) -> None:
    did: list[str] = []

    def start(what: str, code: int) -> int:
        did.append(what)
        return code

    monkeypatch.setattr(Launcher, "run", lambda _self: start("launcher", 0))
    monkeypatch.setattr(cli, "main", lambda: start("command", 1))
    monkeypatch.setattr(sys, "argv", ["magnet", "run"])
    assert launch.main() == 1  # in a console: the error is shown, nothing is retried
    monkeypatch.setattr(launch, "_windowless", lambda: True)
    assert launch.main() == 0
    monkeypatch.setattr(sys, "argv", ["magnet", "status"])
    launch.main()
    assert did == ["command", "launcher", "command"] and log() == []


def test_the_engine_does_not_depend_on_the_starter_of_the_venv(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[list[str], dict[str, str]]] = []

    def popen(args: list[str], *, env: dict[str, str], **_: object) -> None:
        seen.append((args, env))

    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(sys, "argv", ["magnet", "--config", "x.toml", "run"])
    monkeypatch.setattr(sys, "executable", r"C:\v\pythonw.exe")
    monkeypatch.setattr(sys, "_base_executable", r"C:\real\pythonw.exe")
    launch.start_engine()
    monkeypatch.setattr(sys, "_base_executable", r"C:\v\pythonw.exe")  # no venv
    launch.start_engine()
    (args, env), (args2, env2) = seen
    assert args == [r"C:\real\pythonw.exe", "-m", "magnet", "--config", "x.toml", "run"]
    assert env[launch._VENV_ENV] == r"C:\v\pythonw.exe" and env[launch.ENGINE_ENV] == "1"
    assert args2[0] == r"C:\v\pythonw.exe" and launch._VENV_ENV not in env2


def test_log_path_matches_settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from magnet.core.config import load_settings

    assert launch.startup_log_path().parent == load_settings().log_dir
    monkeypatch.setenv("MAGNET_DATA_DIR", str(tmp_path))
    assert launch.startup_log_path().parent == load_settings().log_dir


def test_reading_a_broken_log(tmp_path: Path) -> None:
    path = tmp_path / "startup.log"
    assert launch.read_startup_log(path) == []
    path.write_text('{"msg": "a"}\nnot json\n[1]\n\n{"msg": "b"', "utf-8")
    assert launch.read_startup_log(path) == [{"msg": "a"}]


def test_the_launcher_stays_small() -> None:
    """It waits next to the engine all day: none of the big libraries may get into it."""
    code = (
        "import sys, magnet.launch;"
        "print([m for m in ('sqlalchemy', 'pydantic', 'watchdog', 'PIL', 'fastapi')"
        " if m in sys.modules])"
    )
    done = subprocess.run([sys.executable, "-c", code], check=True, capture_output=True, text=True)
    assert json.loads(done.stdout.replace("'", '"')) == []


def test_no_compiled_sqlalchemy_module_is_loaded() -> None:
    code = (
        "import sys, magnet.cli, magnet.engine.engine, sqlalchemy.util as u;"
        "bad = [n for n, m in sys.modules.items() if n.startswith('sqlalchemy')"
        " and str(getattr(m, '__file__', '')).endswith('.pyd')];"
        "assert not bad, bad; assert not u.has_compiled_ext()"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


# ------------------------------------------------------------------ what magnet status says


def test_status_tells_crashes_and_failed_starts(monkeypatch: pytest.MonkeyPatch) -> None:
    from magnet.core.clock import FakeClock, SystemClock
    from magnet.core.config import load_settings
    from magnet.engine import health, status_report

    settings, now = load_settings(), SystemClock().now_ms()
    settings.data_dir.mkdir(parents=True)

    def said(at: int = now) -> dict[str, tuple[str, str]]:
        checks = status_report.build_report(settings, FakeClock(at)).checks
        return {c.name: (c.level, c.detail) for c in checks}

    def snapshot(written: int, **more: object) -> None:
        health.write_status(settings.data_dir, {"pid": 1, "written_at_ms": written, **more})

    snapshot(now)
    assert not {"crashes", "last start"} & said().keys()
    launch._log(CRASHED, code="0xC0000005", ran_s=5, detail="")
    launch._log(CRASHED, code="1", ran_s=5, detail="")
    level, text = said()["crashes"]
    assert level == "warn" and "2 times" in text and "(code 1)" in text and "startup.log" in text
    assert "crashes" not in said(now + 2 * status_report.DAY_MS)

    launch._log(START_FAILED, error="DatabaseError: malformed\nmore", detail="")
    assert "last start" not in said()  # it runs now
    snapshot(now - 60_000, stopped=True)
    level, text = said()["last start"]
    assert level == "error" and "malformed" in text and "magnet db restore" in text
    snapshot(now + 60_000, stopped=True)  # it worked after that, and was stopped later
    assert "last start" not in said()
