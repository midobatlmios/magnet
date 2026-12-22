"""The Magnet engine (spec §12 process model, architecture §1).

Start order (each step relies on the ones before it):

1. ``magnet.lock`` — only one writing process (D6);
2. migrate the database to head;
3. the single writer (M1.2);
4. privacy: exclusions from the DB (M1.3), pause file (M1.4), screenshot history;
5. ``engine_start`` marker and an immediate heartbeat;
6. watched folders (M1.8), file chain: watcher (M1.9) → download tracker (M1.10)
   → stability gate (M1.11) → pipeline (identity, metadata, origins → one write);
7. the watcher starts *before* the catch-up scan (M1.15), so nothing slips
   between them; then the periodic rescanner (M1.14);
8. window collector (hooks M1.5 + poll M1.6) and idle detector (M1.7);
9. timers: housekeeping (pause markers, abandoned downloads, CLI commands), heartbeat, and
   title retention (M1.22: once at start, then hourly), activity sessions (M3.5: once at
   start, then every 5 minutes), files missing from the search index (M4.1: once at
   start, then hourly), and the health snapshot in ``status.json`` read by
   ``magnet status`` (M1.23, every 10 s).

``stop()`` runs in reverse; every step is guarded so one failing part cannot
leave the others running or the lock held. A clean stop is recorded last.

Windows APIs are injectable so the whole engine runs in tests with fakes.
"""

from __future__ import annotations

import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass, field

from sqlalchemy import Engine as DbEngine
from sqlalchemy.orm import Session

from magnet.collectors.context_sink import ContextSink
from magnet.collectors.downloads import DownloadTracker
from magnet.collectors.file_watcher import FileEventProcessor, FileWatcher
from magnet.collectors.idle import IdleDetector, InputApi
from magnet.collectors.known_folders import (
    FolderApi,
    WatchedFolder,
    resolve_watched_folders,
    watch_roots,
)
from magnet.collectors.periodic import PeriodicThread
from magnet.collectors.rescan import Rescanner
from magnet.collectors.startup import CatchUpResult, catch_up
from magnet.collectors.window_collector import WindowApi, WindowCollector, WinEventHookThread
from magnet.core.clock import Clock, SystemClock
from magnet.core.config import Settings
from magnet.core.errors import MagnetError
from magnet.core.logging import get_logger
from magnet.core.observations import ContextEvent, FileObservation, WindowObservation
from magnet.database import migrate
from magnet.database.engine import create_db_engine
from magnet.database.lock import WriteLock
from magnet.database.repositories import engine_state
from magnet.database.repositories import files as files_repo
from magnet.database.repositories.exclusions import load_exclusion_set
from magnet.database.write_queue import WriteQueue
from magnet.engine import health
from magnet.engine.commands import CommandInbox
from magnet.engine.decisions import LiveAttribution
from magnet.engine.inputs import load_projects
from magnet.engine.pipeline import FilePipeline
from magnet.files.stability import StabilityGate
from magnet.origin.screenshot import ForegroundHistory
from magnet.privacy.pause import PauseControl
from magnet.privacy.redaction import PrivacyFilter
from magnet.privacy.retention import RETENTION_INTERVAL_S, RetentionJob
from magnet.search.index import INDEX_INTERVAL_S, SearchIndexJob
from magnet.sessions.manager import SESSIONS_INTERVAL_S, SessionJob

log = get_logger(__name__)

HEARTBEAT_S = 60.0
# GATE M1 / D18: the engine measures itself during the real run (footprint.jsonl).
FOOTPRINT_S = 600.0
FOOTPRINT_FILE = "footprint.jsonl"
# Once a second: notices `magnet pause` promptly (a 5 s tick missed short pauses'
# markers in M1.21 tests); it only reads one tiny file, so the cost is negligible.
HOUSEKEEPING_S = 1.0


class DbKnownFiles:
    """``rescan.KnownFiles`` backed by the database (read-only sessions)."""

    def __init__(self, db: DbEngine) -> None:
        self._db = db

    def known_under(self, folder: str) -> dict[str, tuple[int, int]]:
        with Session(self._db) as s:
            return files_repo.present_under(s, folder)


@dataclass
class EngineParts:
    """Handles to the running parts (for status, M1.23, and tests)."""

    db: DbEngine | None = None
    queue: WriteQueue | None = None
    sink: ContextSink | None = None
    history: ForegroundHistory | None = None
    pipeline: FilePipeline | None = None
    tracker: DownloadTracker | None = None
    gate: StabilityGate | None = None
    processor: FileEventProcessor | None = None
    watcher: FileWatcher | None = None
    rescanner: Rescanner | None = None
    collector: WindowCollector | None = None
    idle: IdleDetector | None = None
    folders: list[WatchedFolder] = field(default_factory=list)
    catch_up: CatchUpResult | None = None
    threads: list[PeriodicThread] = field(default_factory=list)
    hooks: WinEventHookThread | None = None
    retention: RetentionJob | None = None
    sessions: SessionJob | None = None
    commands: CommandInbox | None = None


def _default_apis() -> tuple[WindowApi | None, InputApi | None, FolderApi | None]:
    if sys.platform != "win32":  # pragma: no cover
        return None, None, None
    from magnet.collectors.win32 import Win32FolderApi, Win32InputApi, Win32WindowApi

    return Win32WindowApi(), Win32InputApi(), Win32FolderApi()


class MagnetEngine:
    def __init__(
        self,
        settings: Settings,
        *,
        clock: Clock | None = None,
        window_api: WindowApi | None = None,
        input_api: InputApi | None = None,
        folder_api: FolderApi | None = None,
        use_hooks: bool = True,
        use_defaults: bool = True,
        gate_tick_s: float = 0.25,
    ) -> None:
        self.settings = settings
        self.clock = clock or SystemClock()
        if use_defaults:
            dw, di, df = _default_apis()
            window_api, input_api, folder_api = window_api or dw, input_api or di, folder_api or df
        self._window_api = window_api
        self._input_api = input_api
        self._folder_api = folder_api
        self._use_hooks = use_hooks and sys.platform == "win32"
        self._gate_tick_s = gate_tick_s
        self._lock = WriteLock(settings.data_dir)
        self.parts = EngineParts()
        self._running = False
        self.started_at_ms: int | None = None
        self._clean_stop = False

    @property
    def running(self) -> bool:
        return self._running

    # ------------------------------------------------------------ start

    def start(self) -> MagnetEngine:
        if self._running:
            raise RuntimeError("engine already running")
        s, p = self.settings, self.parts
        self._lock.acquire()  # raises LockHeldError if another engine runs
        self.started_at_ms = self.clock.now_ms()
        try:
            migrate.upgrade(s.db_path)
            p.db = create_db_engine(s.db_path)
            p.queue = WriteQueue(p.db).start()
            with Session(p.db) as session:
                exclusions = load_exclusion_set(session)
                last_run = engine_state.last_run_ms(session)
            privacy = PrivacyFilter(exclusions)
            pause = PauseControl(s.data_dir, self.clock)
            p.history = ForegroundHistory()
            p.sink = ContextSink(p.queue, privacy, pause, self.clock, on_stored=p.history.add)
            self._marker(ContextEvent.ENGINE_START)
            self._heartbeat()

            self._start_files(privacy, pause, last_run)
            self._start_collectors()
            p.commands = CommandInbox(s.data_dir, p.queue, self.clock)
            p.threads.append(
                PeriodicThread(
                    self._housekeeping, HOUSEKEEPING_S, name="magnet-housekeeping"
                ).start()
            )
            p.threads.append(
                PeriodicThread(self._heartbeat, HEARTBEAT_S, name="magnet-heartbeat").start()
            )
            p.retention = RetentionJob(p.queue, self.clock, s.title_retention_days, db=p.db)
            p.threads.append(
                PeriodicThread(
                    p.retention.run,
                    RETENTION_INTERVAL_S,
                    name="magnet-retention",
                    run_immediately=True,
                ).start()
            )
            p.sessions = SessionJob(
                p.queue,
                self.clock,
                idle_threshold_ms=s.idle_threshold_s * 1000,
                load_projects=load_projects,
            )
            p.threads.append(
                PeriodicThread(
                    p.sessions.run,
                    SESSIONS_INTERVAL_S,
                    name="magnet-sessions",
                    run_immediately=True,
                ).start()
            )
            p.threads.append(
                PeriodicThread(
                    SearchIndexJob(p.queue).run,
                    INDEX_INTERVAL_S,
                    name="magnet-search-index",
                    run_immediately=True,
                ).start()
            )
            p.threads.append(
                PeriodicThread(
                    self._log_footprint,
                    FOOTPRINT_S,
                    name="magnet-footprint",
                    run_immediately=True,
                ).start()
            )
            p.threads.append(
                PeriodicThread(
                    self._write_status,
                    health.STATUS_INTERVAL_S,
                    name="magnet-status",
                    run_immediately=True,
                ).start()
            )
        except BaseException:
            self._running = True  # let stop() unwind whatever started
            self.stop(clean=False)
            raise
        self._running = True
        log.info("engine started")
        return self

    def _start_files(
        self, privacy: PrivacyFilter, pause: PauseControl, last_run: int | None
    ) -> None:
        s, p = self.settings, self.parts
        if p.queue is None or p.db is None:
            raise RuntimeError("writer and database must be started first")
        if self._folder_api is None:
            raise MagnetError("no way to resolve watched folders on this system")
        p.folders = resolve_watched_folders(
            self._folder_api, s.watched_known_folders, s.extra_watched_folders
        )
        roots = [str(f.path) for f in watch_roots(p.folders)]
        p.pipeline = FilePipeline(
            p.queue,
            privacy,
            p.folders,
            pause=pause,
            history=p.history,
            attribute=LiveAttribution(s.idle_threshold_s * 1000, self.clock),
        )
        p.tracker = DownloadTracker()
        p.gate = StabilityGate(
            p.pipeline.handle,
            self.clock,
            is_pending=p.tracker.is_pending,
            checks=s.stability_checks,
            interval_ms=int(s.stability_interval_s * 1000),
            dedup_ms=int(s.dedup_window_s * 1000),
        )
        known = DbKnownFiles(p.db)
        p.rescanner = Rescanner(
            roots, known, self._into_tracker, self.clock, interval_s=s.rescan_interval_s
        )
        p.processor = FileEventProcessor(
            roots, self._into_tracker, self.clock, request_rescan=p.rescanner.request
        )
        p.watcher = FileWatcher(p.processor, roots, on_events_lost=p.rescanner.on_events_lost)
        p.threads.append(PeriodicThread(p.gate.tick, self._gate_tick_s, name="magnet-gate").start())
        p.watcher.start()  # before the catch-up scan: nothing slips in between
        p.catch_up = catch_up(
            roots, known, p.gate.submit, self.clock, last_run_ms=last_run, tracker=p.tracker
        )
        p.rescanner.start()

    def _start_collectors(self) -> None:
        s, p = self.settings, self.parts
        if p.sink is None:
            raise RuntimeError("context sink must be started first")
        if self._window_api is not None:
            p.collector = WindowCollector(self._window_api, p.sink.record, self.clock)
            p.collector.poll()  # record the window in front right now
            if self._use_hooks:
                p.hooks = WinEventHookThread(p.collector.on_winevent).start()
            p.threads.append(
                PeriodicThread(
                    p.collector.poll, s.window_poll_interval_s, name="magnet-window-poll"
                ).start()
            )
        if self._input_api is not None:
            p.idle = IdleDetector(
                self._input_api,
                p.sink.record,
                self.clock,
                threshold_ms=s.idle_threshold_s * 1000,
                check_interval_ms=int(s.idle_check_interval_s * 1000),
            )
            p.threads.append(
                PeriodicThread(p.idle.check, s.idle_check_interval_s, name="magnet-idle").start()
            )

    # ------------------------------------------------------------ helpers

    def _into_tracker(self, obs: FileObservation) -> None:
        p = self.parts
        if p.tracker is None or p.gate is None:
            return  # file chain not started (or already torn down)
        for out in p.tracker.process(obs):
            p.gate.submit(out)

    def _marker(self, event: ContextEvent) -> None:
        if self.parts.sink is not None:
            self.parts.sink.record(WindowObservation(ts=self.clock.now_ms(), event=event))

    def _heartbeat(self) -> None:
        q = self.parts.queue
        if q is not None:
            now = self.clock.now_ms()
            q.submit(lambda session: engine_state.record_heartbeat(session, now))

    def _log_footprint(self) -> None:
        """One JSON line: own CPU-seconds, memory and power source (GATE M1, D18)."""
        import json
        import os

        from magnet.core.procstats import ProcessMonitor, power_source

        with ProcessMonitor(os.getpid()) as mon:
            s = mon.sample()
        line = {
            "ts": self.clock.now_ms(),
            "pid": os.getpid(),
            "started_at_ms": self.started_at_ms,
            "cpu_s": round(s.cpu_s, 3),
            "working_set": s.working_set,
            "private": s.private,
            "power": power_source(),
        }
        path = self.settings.data_dir / FOOTPRINT_FILE
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(line) + "\n")

    def _write_status(self, *, stopped: bool = False) -> None:
        data = health.snapshot(
            self.parts,
            now_ms=self.clock.now_ms(),
            started_at_ms=self.started_at_ms,
            stopped=stopped,
        )
        data["clean_stop"] = stopped and self._clean_stop
        try:
            health.write_status(self.settings.data_dir, data)
        except OSError:
            # e.g. a reader has the file open at that instant (Windows); next tick retries
            log.warning("status file not written", exc_info=True)

    def _housekeeping(self) -> None:
        p = self.parts
        if p.sink is not None:
            p.sink.check_pause()
        if p.tracker is not None:
            p.tracker.expire(self.clock.now_ms())
        if p.commands is not None:
            p.commands.process()

    # ------------------------------------------------------------ stop

    def stop(self, *, clean: bool = True) -> None:
        if not self._running:
            return
        p = self.parts
        self._clean_stop = clean
        steps: list[tuple[str, Callable[[], object]]] = []
        if p.hooks is not None:
            steps.append(("hooks", p.hooks.stop))
        for t in reversed(p.threads):
            steps.append((f"thread {id(t)}", t.stop))
        if p.watcher is not None:
            steps.append(("watcher", p.watcher.stop))
        if p.rescanner is not None:
            steps.append(("rescanner", p.rescanner.stop))
        if p.gate is not None:
            steps.append(("gate flush", p.gate.flush))
        if clean:
            steps.append(("engine_stop marker", lambda: self._marker(ContextEvent.ENGINE_STOP)))
            if p.queue is not None:
                queue, now = p.queue, self.clock.now_ms()
                steps.append(
                    (
                        "clean stop",
                        lambda: queue.call(lambda s: engine_state.record_clean_stop(s, now)),
                    )
                )
        if p.queue is not None:
            steps.append(("writer", p.queue.stop))
        steps.append(("status file", lambda: self._write_status(stopped=True)))
        if p.db is not None:
            steps.append(("database", p.db.dispose))
        steps.append(("lock", self._lock.release))
        for name, step in steps:
            try:
                step()
            except Exception:
                log.exception("engine stop step failed", extra={"step": name})
        p.threads.clear()
        self._running = False
        log.info("engine stopped")

    def run_until(self, stop_event: threading.Event) -> None:
        """Start, block until ``stop_event`` is set (or Ctrl+C), then stop cleanly."""
        self.start()
        try:
            while not stop_event.wait(1.0):
                pass
        except KeyboardInterrupt:
            log.info("interrupted")
        finally:
            self.stop()
