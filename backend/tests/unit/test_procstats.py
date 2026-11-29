"""M1.24: process CPU/memory sampling and the footprint script's summary maths."""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import time
from pathlib import Path
from types import ModuleType

import pytest

from magnet.core.procstats import (
    MB,
    ProcessMonitor,
    ProcSample,
    cpu_percent,
    logical_cpus,
    power_source,
)

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "footprint.py"


def load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("footprint", SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["footprint"] = mod
    spec.loader.exec_module(mod)
    return mod


def s(
    wall: float, cpu: float, ws_mb: float = 50, peak_mb: float = 60, priv_mb: float = 40
) -> ProcSample:
    return ProcSample(wall, cpu, int(ws_mb * MB), int(peak_mb * MB), int(priv_mb * MB))


def test_cpu_percent_maths() -> None:
    assert cpu_percent(s(0, 0), s(10, 0.2)) == pytest.approx(2.0)  # 0.2 s of CPU in 10 s
    assert cpu_percent(s(0, 0), s(10, 0.2), cpus=4) == pytest.approx(0.5)
    assert cpu_percent(s(5, 1), s(5, 2)) == 0.0  # no wall time
    assert cpu_percent(s(0, 2), s(1, 1)) == 0.0  # never negative
    assert logical_cpus() >= 1
    assert power_source() in {"ac", "battery", "unknown"}


def test_samples_own_process() -> None:
    with ProcessMonitor(os.getpid()) as mon:
        assert mon.alive()
        a = mon.sample()
        end = time.monotonic() + 0.3
        while time.monotonic() < end:  # burn CPU
            sum(range(1000))
        b = mon.sample()
    assert b.cpu_s > a.cpu_s
    assert 5 * MB < b.working_set <= b.peak_working_set
    assert b.private > 0
    assert cpu_percent(a, b) > 20  # mostly busy for 0.3 s


@pytest.mark.skipif(sys.platform != "win32", reason="other processes only on Windows")
def test_samples_child_and_sees_it_exit() -> None:
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        time.sleep(0.5)
        with ProcessMonitor(child.pid) as mon:
            assert mon.alive() and mon.sample().working_set > 0
            child.kill()
            child.wait(10)
            assert not mon.alive()
    finally:
        if child.poll() is None:
            child.kill()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows process API")
def test_unknown_pid_raises() -> None:
    with pytest.raises(OSError):
        ProcessMonitor(0x7FFFFFF0)


# ------------------------------------------------------------------ script maths


def test_summarise_phases_and_steady_average() -> None:
    fp = load_script()
    samples = [
        ("startup", s(0, 0.0, ws_mb=40, peak_mb=90)),
        ("startup", s(10, 5.0, ws_mb=80, peak_mb=90)),  # startup scan: 50 % of a core
        ("idle", s(20, 5.1, ws_mb=60)),
        ("idle", s(30, 5.2, ws_mb=60)),  # idle 1 %
        ("active", s(40, 5.5, ws_mb=70, priv_mb=55)),
        ("active", s(50, 5.8, ws_mb=70)),  # active 3 %
    ]
    out = fp.summarise(samples, cpus=2)
    ph = out["phases"]
    assert ph["startup"]["cpu_core_pct"] == pytest.approx(50.0)
    assert ph["idle"]["cpu_core_pct"] == pytest.approx(1.0)  # measured from end of startup
    assert ph["active"]["cpu_core_pct"] == pytest.approx(3.0)
    assert ph["active"]["cpu_machine_pct"] == pytest.approx(1.5)
    assert out["steady_cpu_core_pct"] == pytest.approx(2.0)  # 0.8 s over 40 s, startup excluded
    assert out["peak_working_set_mb"] == 90.0 and out["max_private_mb"] == 55.0
    assert out["max_sample_gap_s"] == 10.0
    assert fp.verdict(out) == {"valid": True, "cpu": False, "memory": True}  # 2.0 is not < 2.0


def test_verdict_thresholds() -> None:
    fp = load_script()
    ok = {"steady_cpu_core_pct": 1.9, "peak_working_set_mb": 149.9, "max_sample_gap_s": 1.0}
    assert fp.verdict(ok) == {"valid": True, "cpu": True, "memory": True}
    assert fp.verdict({**ok, "max_sample_gap_s": 300.0})["valid"] is False  # machine slept
    bad = {"peak_working_set_mb": 151}
    assert fp.verdict(bad) == {"valid": True, "cpu": False, "memory": False}


def test_gate_report_footprint_skips_sleep_and_restarts() -> None:
    spec = importlib.util.spec_from_file_location("gate_report", SCRIPT.with_name("gate_report.py"))
    assert spec is not None and spec.loader is not None
    gr = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gr)
    ten_min = 600_000
    lines = [
        {
            "pid": 1,
            "ts": 0,
            "cpu_s": 0.0,
            "working_set": 80 * MB,
            "private": 60 * MB,
            "power": "ac",
        },
        {
            "pid": 1,
            "ts": ten_min,
            "cpu_s": 6.0,
            "working_set": 90 * MB,
            "private": 61 * MB,
            "power": "ac",
        },
        # machine asleep 8 h: not counted
        {
            "pid": 1,
            "ts": ten_min + 8 * 3_600_000,
            "cpu_s": 7.0,
            "working_set": 85 * MB,
            "private": 61 * MB,
            "power": "battery",
        },
        {
            "pid": 2,
            "ts": 0,
            "cpu_s": 100.0,
            "working_set": 70 * MB,
            "private": 50 * MB,
            "power": "battery",
        },  # restart: new pid, cpu from 0
        {
            "pid": 2,
            "ts": ten_min,
            "cpu_s": 106.0,
            "working_set": 70 * MB,
            "private": 50 * MB,
            "power": "battery",
        },
    ]
    f = gr.footprint(lines)
    assert f["cpu_core_pct"] == pytest.approx(1.0)  # 12 s over 20 min
    assert f["hours_measured"] == pytest.approx(0.3)
    assert f["peak_working_set_mb"] == 90.0 and f["battery_share"] == 0.5
