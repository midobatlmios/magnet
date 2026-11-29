"""M1.24 footprint check (spec §2.8): < 2 % average CPU, < 150 MB memory, no
noticeable delay to file operations.

Runs the real engine (``python -m magnet run``) as a child process and samples it
once a second with ``magnet.core.procstats``. Nothing is installed or left behind:
data directory and watched folder live in a temp folder that is deleted at the end
(unless ``--keep``).

Modes
-----
default (synthetic)
    Watches only a temp folder seeded with ``--seed-files`` existing files, then:
    ``idle`` phase, ``active`` phase (new files, simulated browser downloads,
    edits, deletes, one burst), ``after`` phase. Rescan interval is the real
    default (15 min); ``--rescan-s 60`` puts several rescans inside the run
    (a stress run, harsher than real use). The startup phase lasts until the
    backlog of seeded files is fully processed (gate and writer empty).
    The window collector and idle detector use the real Windows APIs: the titles
    they record go to the temp database, which is deleted afterwards.
--real-folders
    Watches the real known folders (Desktop, Downloads, Pictures, Screenshots)
    for ``--real-minutes`` with no generated load — the real catch-up scan and
    real activity. Still a temp database, deleted afterwards. Needs the user's OK.

CPU is reported per core (100 % = one logical CPU busy; strict) and per machine
(what Task Manager shows). The verdict uses the strict per-core number, averaged
over everything after the startup scan. Memory: peak working set.

Usage::

    python scripts/footprint.py [--idle-min 3 --active-min 5 --after-min 1] [--out FILE]
"""

from __future__ import annotations

import argparse
import contextlib
import itertools
import json
import os
import random
import shutil
import signal
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from magnet.core.procstats import (
    MB,
    ProcessMonitor,
    ProcSample,
    cpu_percent,
    logical_cpus,
    power_source,
)

CPU_TARGET_PCT = 2.0
MEM_TARGET_MB = 150.0
LATENCY_FILES = 200


# ------------------------------------------------------------------ sampling


@dataclass
class Sampler:
    pid: int
    interval_s: float = 1.0
    phase: str = "startup"
    samples: list[tuple[str, ProcSample]] = field(default_factory=list)
    _stop: threading.Event = field(default_factory=threading.Event)

    def start(self) -> Sampler:
        self._mon = ProcessMonitor(self.pid)
        self._thread = threading.Thread(target=self._run, name="sampler", daemon=True)
        self._thread.start()
        return self

    def _run(self) -> None:
        while not self._stop.is_set():
            if not self._mon.alive():
                return
            with contextlib.suppress(OSError):
                self.samples.append((self.phase, self._mon.sample()))
            self._stop.wait(self.interval_s)

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(5)
        self._mon.close()


def summarise(samples: list[tuple[str, ProcSample]], cpus: int) -> dict[str, Any]:
    """Per-phase and overall CPU / memory figures from labelled samples."""
    phases: dict[str, list[ProcSample]] = {}
    for name, s in samples:
        phases.setdefault(name, []).append(s)
    out: dict[str, Any] = {"phases": {}}
    prev: ProcSample | None = None
    order = list(dict.fromkeys(n for n, _ in samples))
    for name in order:
        ss = phases[name]
        first = prev or ss[0]  # measure from the end of the previous phase: no gap
        last = ss[-1]
        out["phases"][name] = {
            "seconds": round(last.wall_s - first.wall_s, 1),
            "cpu_core_pct": round(cpu_percent(first, last), 3),
            "cpu_machine_pct": round(cpu_percent(first, last, cpus=cpus), 3),
            "ws_avg_mb": round(statistics.fmean(s.working_set for s in ss) / MB, 1),
            "ws_max_mb": round(max(s.working_set for s in ss) / MB, 1),
            "private_max_mb": round(max(s.private for s in ss) / MB, 1),
        }
        prev = last
    steady = [s for n, s in samples if n != "startup"]
    if len(steady) >= 2:
        # Start at the last startup sample, so the whole steady period is covered.
        start_idx = next(i for i, (n, _) in enumerate(samples) if n != "startup")
        a = samples[start_idx - 1][1] if start_idx > 0 else steady[0]
        out["steady_cpu_core_pct"] = round(cpu_percent(a, steady[-1]), 3)
        out["steady_cpu_machine_pct"] = round(cpu_percent(a, steady[-1], cpus=cpus), 3)
    walls = [s.wall_s for _, s in samples]
    # Samples are 1 s apart; a long gap means the machine slept or the sampler was
    # starved, and the idle time would water the CPU average down: run not valid.
    gaps = (b - a for a, b in itertools.pairwise(walls))
    out["max_sample_gap_s"] = round(max(gaps, default=0.0), 1)
    out["peak_working_set_mb"] = round(max(s.peak_working_set for _, s in samples) / MB, 1)
    out["max_private_mb"] = round(max(s.private for _, s in samples) / MB, 1)
    return out


MAX_GAP_S = 10.0


def verdict(summary: dict[str, Any]) -> dict[str, bool]:
    return {
        "valid": summary.get("max_sample_gap_s", 0.0) <= MAX_GAP_S,
        "cpu": summary.get("steady_cpu_core_pct", 1e9) < CPU_TARGET_PCT,
        "memory": summary["peak_working_set_mb"] < MEM_TARGET_MB,
    }


# ------------------------------------------------------------------ workload


def write_file(path: Path, size: int) -> float:
    """Create + write + close; returns seconds taken."""
    t = time.perf_counter()
    with path.open("wb") as fh:
        fh.write(os.urandom(size))
    return time.perf_counter() - t


def latency_ms(folder: Path, n: int = LATENCY_FILES) -> dict[str, float]:
    folder.mkdir(parents=True, exist_ok=True)
    times = [write_file(folder / f"lat-{i:04}.txt", 4_096) * 1000 for i in range(n)]
    times.sort()
    return {
        "median_ms": round(statistics.median(times), 3),
        "p95_ms": round(times[int(0.95 * (n - 1))], 3),
        "max_ms": round(times[-1], 3),
    }


def seed(folder: Path, n: int) -> None:
    rnd = random.Random(1)  # noqa: S311 - test data, not security
    for i in range(n):
        d = folder / f"project-{i % 20:02}" / f"sub-{i % 7}"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"file-{i:05}.{rnd.choice(['txt', 'pdf', 'png', 'docx', 'py'])}").write_bytes(
            os.urandom(rnd.randint(100, 20_000))
        )


class Workload:
    """Steady user-like activity in the watched folder, on its own thread."""

    def __init__(self, folder: Path, seconds: float) -> None:
        self.folder = folder / "activity"
        self.folder.mkdir(parents=True, exist_ok=True)
        self.seconds = seconds
        self.created = 0
        self.downloads = 0
        self.burst = 0
        self.rnd = random.Random(2)  # noqa: S311 - test data
        self.latencies: list[float] = []

    def run(self) -> None:
        start = time.monotonic()
        end, burst_at = start + self.seconds, start + self.seconds / 2
        tick = 0
        while time.monotonic() < end:
            tick += 1
            for _ in range(2):  # two new files a second
                p = self.folder / f"new-{self.created:05}.txt"
                self.latencies.append(write_file(p, self.rnd.randint(500, 200_000)) * 1000)
                self.created += 1
            if tick % 5 == 0:
                self._download()
            if tick % 3 == 0 and self.created:
                p = self.folder / f"new-{self.rnd.randrange(self.created):05}.txt"
                with contextlib.suppress(OSError), p.open("ab") as fh:
                    fh.write(b"edit\n")
            if tick % 30 == 0 and self.created > 10:
                with contextlib.suppress(OSError):
                    (self.folder / f"new-{self.rnd.randrange(self.created):05}.txt").unlink()
            if not self.burst and time.monotonic() >= burst_at:
                b = self.folder / "burst"
                b.mkdir(exist_ok=True)
                for i in range(300):  # e.g. an archive extracted
                    (b / f"item-{i:03}.bin").write_bytes(os.urandom(2_000))
                self.burst = 300
            time.sleep(max(0.0, start + tick - time.monotonic()))  # one tick a second

    def _download(self) -> None:
        """Firefox-style: write a .part file in chunks, then rename it."""
        name = f"download-{self.downloads:04}.zip"
        part = self.folder / f"{name}.part"
        with part.open("wb") as fh:
            for _ in range(5):
                fh.write(os.urandom(100_000))
                fh.flush()
                time.sleep(0.05)
        part.replace(self.folder / name)
        self.downloads += 1


# ------------------------------------------------------------------ engine process


def write_config(root: Path, data: Path, watch: Path | None, rescan_s: float = 900.0) -> Path:
    cfg = root / "settings.toml"
    lines = [f"data_dir = '{data.as_posix()}'", "log_level = 'INFO'"]
    if watch is not None:
        lines += [
            "watched_known_folders = []",
            f"extra_watched_folders = ['{watch.as_posix()}']",
            f"rescan_interval_s = {rescan_s}",
        ]
    cfg.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return cfg


def read_status(data: Path) -> dict[str, Any] | None:
    try:
        v = json.loads((data / "status.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return v if isinstance(v, dict) else None


def wait_until(cond: Any, timeout: float, what: str) -> Any:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        v = cond()
        if v:
            return v
        time.sleep(0.2)
    raise SystemExit(f"timed out waiting for {what}")


def start_engine(cfg: Path, log: Path) -> subprocess.Popen[bytes]:
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0
    return subprocess.Popen(  # noqa: S603 - our own interpreter and module
        [sys.executable, "-m", "magnet", "--config", str(cfg), "run"],
        stdout=log.open("wb"),
        stderr=subprocess.STDOUT,
        creationflags=flags,
    )


def stop_engine(proc: subprocess.Popen[bytes]) -> int:
    if sys.platform == "win32":
        proc.send_signal(signal.CTRL_BREAK_EVENT)
    else:  # pragma: no cover
        proc.send_signal(signal.SIGINT)
    try:
        return proc.wait(60)
    except subprocess.TimeoutExpired:
        proc.kill()
        return proc.wait(10)


def db_counts(db: Path) -> dict[str, int]:
    con = sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True)
    try:
        q = lambda sql: con.execute(sql).fetchone()[0]  # noqa: E731
        return {
            "files": q("SELECT count(*) FROM files"),
            "file_events": q("SELECT count(*) FROM file_events"),
            "context_rows": q("SELECT count(*) FROM context_log"),
            "origins": q("SELECT count(*) FROM file_origins"),
        }
    finally:
        con.close()


# ------------------------------------------------------------------ main


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--idle-min", type=float, default=3.0)
    ap.add_argument("--active-min", type=float, default=5.0)
    ap.add_argument("--after-min", type=float, default=1.0)
    ap.add_argument("--seed-files", type=int, default=2_000)
    ap.add_argument("--rescan-s", type=float, default=900.0, help="rescan interval (min 60)")
    ap.add_argument("--real-folders", action="store_true", help="watch the real known folders")
    ap.add_argument("--real-minutes", type=float, default=30.0)
    ap.add_argument("--out", type=Path, help="write the JSON result here")
    ap.add_argument("--keep", action="store_true", help="keep the temp folder (has titles!)")
    args = ap.parse_args(argv)

    root = Path(tempfile.mkdtemp(prefix="magnet-footprint-"))
    data = root / "data"
    watch = None if args.real_folders else root / "watched"
    result: dict[str, Any] = {
        "mode": "real-folders" if args.real_folders else "synthetic",
        "logical_cpus": logical_cpus(),
        "power_at_start": power_source(),
        "python": sys.version.split()[0],
        "targets": {"cpu_core_pct": CPU_TARGET_PCT, "memory_mb": MEM_TARGET_MB},
    }
    proc: subprocess.Popen[bytes] | None = None
    try:
        if watch is not None:
            print(f"seeding {args.seed_files} existing files ...", flush=True)
            seed(watch, args.seed_files)
            result["latency_before"] = latency_ms(watch / "latency-before")
        cfg = write_config(root, data, watch, args.rescan_s)
        result["rescan_interval_s"] = args.rescan_s
        proc = start_engine(cfg, root / "engine.log")
        status = wait_until(lambda: read_status(data), 120, "the engine to start")
        pid = int(status["pid"])
        result["engine_pid"], result["launcher_pid"] = pid, proc.pid
        sampler = Sampler(pid).start()
        print(f"engine pid {pid} (launcher {proc.pid}); startup scan ...", flush=True)
        wait_until(
            lambda: (s := read_status(data)) and s.get("catch_up") is not None, 600, "catch-up"
        )
        # Catch-up only queues the files; startup ends when they are all written.
        quiet: dict[int, bool] = {}  # status write time -> backlog empty then

        def drained() -> bool:
            st = read_status(data) or {}
            c = st.get("components") or {}
            gate, writer = c.get("stability_gate") or {}, c.get("writer") or {}
            quiet[int(st.get("written_at_ms") or 0)] = (
                gate.get("waiting") == 0 and writer.get("pending") == 0
            )
            last = [quiet[k] for k in sorted(quiet)[-2:]]
            return len(last) == 2 and all(last)  # two status writes in a row (~20 s)

        wait_until(drained, 900, "the startup backlog")
        result["startup_s"] = round(time.monotonic() - sampler.samples[0][1].wall_s, 1)

        def phase(name: str, minutes: float, work: Workload | None = None) -> None:
            sampler.phase = name
            print(f"{name}: {minutes:g} min", flush=True)
            if work is not None:
                work.run()
            else:
                time.sleep(minutes * 60)

        if args.real_folders:
            phase("real", args.real_minutes)
        else:
            if watch is None:  # pragma: no cover - set in synthetic mode
                raise RuntimeError("synthetic mode needs a watched folder")
            phase("idle", args.idle_min)
            work = Workload(watch, args.active_min * 60)
            phase("active", args.active_min, work)
            lat = sorted(work.latencies)
            result["latency_during"] = {
                "median_ms": round(statistics.median(lat), 3),
                "p95_ms": round(lat[int(0.95 * (len(lat) - 1))], 3),
                "max_ms": round(lat[-1], 3),
            }
            result["latency_during_small"] = latency_ms(watch / "latency-during")
            result["workload"] = {
                "created": work.created,
                "downloads": work.downloads,
                "burst": work.burst,
            }
            phase("after", args.after_min)

        sampler.stop()
        final_status = read_status(data) or {}
        code = stop_engine(proc)
        proc = None
        stopped = read_status(data) or {}
        result["engine_exit_code"] = code
        result["power_at_end"] = power_source()
        result["clean_stop"] = bool(stopped.get("clean_stop"))
        result["engine_components"] = final_status.get("components")
        result["db"] = db_counts(data / "magnet.db")
        result["summary"] = summarise(sampler.samples, logical_cpus())
        result["verdict"] = verdict(result["summary"])
    finally:
        if proc is not None:
            stop_engine(proc)
        if args.keep:
            print(f"kept: {root}")
        else:
            shutil.rmtree(root, ignore_errors=True)

    text = json.dumps(result, indent=2)
    if args.out:
        args.out.write_text(text + "\n", encoding="utf-8")
    print(text)
    v = result["verdict"]
    if not v["valid"]:
        gap = result["summary"]["max_sample_gap_s"]
        print(f"\nRUN NOT VALID: samples {gap} s apart (machine slept?)")
        return 2
    cpu, mem = ("PASS" if v[k] else "FAIL" for k in ("cpu", "memory"))
    print(f"\nCPU {cpu} - memory {mem}")
    return 0 if v["cpu"] and v["memory"] else 1


if __name__ == "__main__":
    sys.exit(main())
