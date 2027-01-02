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
   start, then hourly), content hashes and the files they find again on another
   drive (M6.2, M6.3: a little every minute), the check and the backup of the database
   (M6.5: at start, then hourly), and the health snapshot in ``status.json`` read by
   ``magnet status`` (M1.23, every 10 s).

``stop()`` runs in reverse; every step is guarded so one failing part cannot
leave the others running or the lock held. A clean stop is recorded last.

While it runs, the settings page can change the settings (``apply``, D48), the exclusions
and what is kept (``forget``, D49); only the file chain has to be started again for that.

Windows APIs are injectable so the whole engine runs in tests with fakes.
"""

from __future__ import annotations

import sys
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any, TypeVar

from sqlalchemy import Engine as DbEngine
from sqlalchemy import select
from sqlalchemy.orm import Session

from magnet.collectors.context_sink import ContextSink
from magnet.collectors.downloads import DownloadTracker
from magnet.collectors.file_watcher import FileEventProcessor, FileWatcher
from magnet.collectors.idle import IdleDetector, InputApi
from magnet.collectors.known_folders import (
    FolderApi,
    WatchedFolder,
    is_within,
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
from magnet.database.backups import backup_dir, before_upgrade, finish_restore
from magnet.database.engine import create_db_engine, empty_wal
from magnet.database.lock import WriteLock
from magnet.database.models import FileRow
from magnet.database.repositories import engine_state
from magnet.database.repositories import files as files_repo
from magnet.database.repositories.exclusions import load_exclusion_set
from magnet.database.write_queue import WriteQueue
from magnet.engine import health
from magnet.engine.commands import CommandInbox
from magnet.engine.decisions import LiveAttribution
from magnet.engine.forget import forget
from magnet.engine.hashes import HASH_INTERVAL_S, HashJob
from magnet.engine.inputs import attribution_settings, load_projects
from magnet.engine.moved import MoveMatcher
from magnet.engine.pipeline import FilePipeline
from magnet.engine.reconcile import project_paths
from magnet.engine.safety import SAFETY_INTERVAL_S, SafetyJob
from magnet.engine.texts import READ_INTERVAL_S, TextJob, TextStats
from magnet.files.stability import StabilityGate
from magnet.origin.screenshot import ForegroundHistory
from magnet.privacy.pause import PauseControl
from magnet.privacy.redaction import PrivacyFilter
from magnet.privacy.retention import RETENTION_INTERVAL_S, RetentionJob
from magnet.search.index import INDEX_INTERVAL_S, SearchIndexJob
from magnet.sessions.manager import SESSIONS_INTERVAL_S, SessionJob
from magnet.text.permission import (
    TextAccess,
    files_left_out,
    folders,
    forget_files,
    turn_all_off,
)
from magnet.text.store import TextStore, sweep

log = get_logger(__name__)
T = TypeVar("T")

HEARTBEAT_S = 60.0
# GATE M1 / D18: the engine measures itself during the real run (footprint.jsonl).
FOOTPRINT_S = 600.0
FOOTPRINT_FILE = "footprint.jsonl"
GATE_THREAD = "magnet-gate"
FIRST_LOOK_GRACE_MS = 60_000  # the watcher reports a move some seconds late (D61)
# Once a second: notices `magnet pause` promptly (a 5 s tick missed short pauses'
# markers in M1.21 tests); it only reads one tiny file, so the cost is negligible.
HOUSEKEEPING_S = 1.0
TEXT_INTERVAL_S = 600.0  # looking at 20,000 texts takes 1.4 s of CPU
TEXT_RETRY_S = 60.0
TEXT_CHANGES_S = 1.0  # text of a file that was just recorded differently goes at once (P7)


def _folders(s: Settings) -> tuple[object, object]:
    return s.watched_known_folders, s.extra_watched_folders


class DbKnownFiles:
    """``rescan.KnownFiles`` backed by the database (read-only sessions)."""

    def __init__(self, db: DbEngine) -> None:
        self._db = db

    def known_under(self, folder: str) -> dict[str, tuple[int, int]]:
        with Session(self._db) as s:
            return files_repo.present_under(s, folder)

    def project_folders(self) -> list[str]:
        with Session(self._db) as s:
            return project_paths(s)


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
    privacy: PrivacyFilter | None = None
    pause: PauseControl | None = None
    attribution: LiveAttribution | None = None
    hashes: HashJob | None = None
    moved: MoveMatcher | None = None
    safety: SafetyJob | None = None
    text: TextStore | None = None
    text_access: TextAccess | None = None
    texts: TextJob | None = None
    # What runs beside the engine (the web page, the tray): name → its health now.
    companions: dict[str, Callable[[], dict[str, Any]]] = field(default_factory=dict)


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
        self._first_look: dict[str, int] = {}  # folders not stored yet, and since when (D61)
        self._look_ends_ms: int | None = None
        self._lock = WriteLock(settings.data_dir)
        self.parts = EngineParts()
        self._running = False
        self.started_at_ms: int | None = None
        self._clean_stop = False
        self._text_rules = threading.Lock()
        self._stored_files: deque[int] = deque()  # since the last look at their text
        self._next_sweep = 0.0
        self._changing = threading.RLock()  # one change of the running parts at a time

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
        self._next_sweep = 0.0
        try:
            finish_restore(s.db_path, backup_dir(s.data_dir), self.started_at_ms)
            before_upgrade(s.db_path, backup_dir(s.data_dir), self.started_at_ms)
            migrate.upgrade(s.db_path)
            p.db = create_db_engine(s.db_path)
            p.queue = WriteQueue(p.db).start()
            with Session(p.db) as session:
                exclusions = load_exclusion_set(session)
                last_run = engine_state.last_run_ms(session)
                text_folders, left_out = folders(session), files_left_out(session)
            p.privacy = PrivacyFilter(exclusions)
            p.pause = PauseControl(s.data_dir, self.clock)
            p.text = TextStore(s.data_dir)
            p.text_access = TextAccess(p.privacy, p.pause, text_folders, left_out=left_out)
            p.history = ForegroundHistory()
            p.sink = ContextSink(p.queue, p.privacy, p.pause, self.clock, on_stored=p.history.add)
            p.attribution = LiveAttribution(
                s.idle_threshold_s * 1000, self.clock, attribution_settings(s)
            )
            self._finish_forgetting()
            self._marker(ContextEvent.ENGINE_START)
            self._start_files(last_run)
            self._heartbeat()  # after the first look is noted: "ran before" means "has looked"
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
            p.threads.append(
                PeriodicThread(
                    self._text_round, TEXT_CHANGES_S, name="magnet-text", run_immediately=True
                ).start()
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
            p.safety = SafetyJob(
                p.db,
                p.queue,
                self.clock,
                s.data_dir,
                s.db_path,
                lambda: self.settings.title_retention_days,
            )
            p.threads.append(
                PeriodicThread(
                    p.safety.run, SAFETY_INTERVAL_S, name="magnet-safety", run_immediately=True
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
            p.hashes = HashJob(
                p.db,
                p.queue,
                p.privacy,
                self.clock,
                partial_over_mb=s.hash_partial_over_mb,
                pause=p.pause,
                idle_ms=self._input_api.idle_ms if self._input_api is not None else None,
            )
            p.moved = MoveMatcher(p.db, p.queue, p.privacy, self.clock, pause=p.pause)
            p.threads.append(
                PeriodicThread(self._hash_round, HASH_INTERVAL_S, name="magnet-hashes").start()
            )
            hashes = p.hashes
            p.texts = TextJob(
                p.db,
                p.text,
                p.text_access,
                p.pause,
                self.clock,
                others_first=lambda: hashes.behind,
            )
            p.threads.append(
                PeriodicThread(p.texts.run, READ_INTERVAL_S, name="magnet-read-text").start()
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

    def _start_files(self, last_run: int | None) -> None:
        """Everything that follows files. ``last_run`` None: a quiet first look (D17)."""
        s, p = self.settings, self.parts
        if p.queue is None or p.db is None or p.privacy is None:
            raise RuntimeError("writer and database must be started first")
        if self._folder_api is None:
            raise MagnetError("no way to resolve watched folders on this system")
        p.folders = resolve_watched_folders(
            self._folder_api, s.watched_known_folders, s.extra_watched_folders
        )
        roots = [str(f.path) for f in watch_roots(p.folders)]
        with Session(p.db) as session:
            before = engine_state.watched(session)
            unfinished = engine_state.first_look(session)
        # Watched for the first time: what lies there already is not new (D17, D48).
        new_roots = [
            r for r in roots if before is not None and not any(is_within(r, b) for b in before)
        ]
        first = roots if last_run is None else new_roots
        looking = {**dict.fromkeys(first, self.clock.now_ms()), **unfinished}
        self._first_look, self._look_ends_ms = looking, None
        # Both notes wait as long as it takes: the writer can have thousands of files to do.
        p.queue.call(lambda session: engine_state.record_first_look(session, looking), None)
        p.pipeline = FilePipeline(
            p.queue,
            p.privacy,
            p.folders,
            pause=p.pause,
            history=p.history,
            rescan=self._rescan,
            attribute=p.attribution,
            first_look=lambda: self._first_look,
            stored=self._file_stored,
        )
        reconciler, db = p.pipeline.reconciler, p.db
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
            roots,
            known,
            self._into_tracker,
            self.clock,
            privacy=p.privacy,
            interval_s=s.rescan_interval_s,
            followed=known.project_folders,
            lost=lambda: reconciler.found_again(db),
        )
        p.processor = FileEventProcessor(
            roots, self._into_tracker, self.clock, request_rescan=p.rescanner.request
        )
        p.watcher = FileWatcher(p.processor, roots, on_events_lost=p.rescanner.on_events_lost)
        gate = PeriodicThread(self._gate_round, self._gate_tick_s, name=GATE_THREAD).start()
        p.threads.insert(0, gate)
        p.watcher.start()  # before the catch-up scan: nothing slips in between
        p.catch_up = catch_up(
            roots,
            known,
            p.gate.submit,
            self.clock,
            last_run_ms=last_run,
            tracker=p.tracker,
            privacy=p.privacy,
            new_roots=new_roots,
            unfinished=unfinished,
        )
        p.queue.call(lambda session: engine_state.record_watched(session, roots), None)
        self._look_ends_ms = self.clock.now_ms() + FIRST_LOOK_GRACE_MS
        p.rescanner.start()

    def _gate_round(self) -> None:
        gate, queue, ends = self.parts.gate, self.parts.queue, self._look_ends_ms
        if gate is None or queue is None:
            return
        gate.tick()
        if not self._first_look or ends is None or self.clock.now_ms() < ends:
            return
        # Not at a stop: what the watcher still holds then is seen at the next start.
        if not gate.waits_since(ends):
            self._first_look = {}  # the old files are all handed to the writer before this
            queue.submit(lambda session: engine_state.record_first_look(session, {}))

    def _file_stops(self) -> list[tuple[str, Callable[[], object]]]:
        """How to stop following files, in order. The last step hands on what waits."""
        p = self.parts
        steps: list[tuple[str, Callable[[], object]]] = []
        if p.watcher is not None:
            steps.append(("watcher", p.watcher.stop))
        if p.rescanner is not None:
            steps.append(("rescanner", p.rescanner.stop))
        if p.gate is not None:
            steps.append(("gate flush", p.gate.flush))
        return steps

    def _restart_files(
        self, last_run: int | None, between: Callable[[], object] | None = None
    ) -> None:
        """Follow files anew, for other folders or after ``between``."""
        p = self.parts
        for thread in [t for t in p.threads if t.name == GATE_THREAD]:
            thread.stop()
            p.threads.remove(thread)
        for _name, stop in self._file_stops():
            stop()
        try:
            if between is not None:
                between()
        finally:
            self._start_files(last_run)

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

    def _hash_round(self) -> None:
        if self.parts.hashes is not None:
            self.parts.hashes.run()
        if self.parts.moved is not None:
            self.parts.moved.run()

    def _rescan(self, folder: str) -> None:
        if self.parts.rescanner is not None:
            self.parts.rescanner.request(folder)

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

    # ------------------------------------------------------------ for the web page

    def add_companion(self, name: str, state: Callable[[], dict[str, Any]]) -> None:
        """Something that runs beside the engine: its health is published from now on."""
        self.parts.companions[name] = state
        self._write_status()

    def apply(self, settings: Settings) -> None:
        """Use these settings from now on, without a restart (settings page, D48)."""
        with self._changing:
            p, old = self.parts, self.settings
            if not self._running or p.attribution is None or p.retention is None:
                raise MagnetError("Magnet is not running")
            self.settings = settings
            if _folders(settings) != _folders(old):
                try:
                    self._restart_files(self.clock.now_ms())
                except Exception as exc:
                    log.exception("the new folders cannot be watched")
                    self.settings = old
                    self._restart_files(self.clock.now_ms())
                    raise MagnetError("these folders cannot be watched") from exc
            p.attribution.settings = attribution_settings(settings)
            if p.retention.days != settings.title_retention_days:
                p.retention.days = settings.title_retention_days
                p.retention.run()
                if p.safety is not None:
                    p.safety.clear_titles()
        self._write_status()

    def exclusions_changed(self) -> None:
        """Read them again; they count for the very next window and file."""
        p = self.parts
        if p.db is None or p.privacy is None:
            raise MagnetError("Magnet is not running")
        with Session(p.db) as session:
            p.privacy.update(load_exclusion_set(session))
        try:
            self._sweep_text()
        except MagnetError:  # the exclusion counts all the same
            log.error("excluded text is not removed yet; tried again soon")

    def _file_stored(self, file_id: int) -> None:
        if self.parts.text is not None and self.parts.text.path.exists():
            self._stored_files.append(file_id)

    def _text_round(self) -> None:
        if time.monotonic() >= self._next_sweep:
            self._sweep_text()
            self._next_sweep = time.monotonic() + TEXT_INTERVAL_S
        just = {self._stored_files.popleft() for _ in range(len(self._stored_files))}
        if just:
            self._sweep_text(just)

    def _sweep_text(self, only: Iterable[int] | None = None) -> None:
        """Remove text that Magnet may not keep any more (D68)."""
        p = self.parts
        if p.db is None or p.text is None or p.text_access is None:
            return
        access = self._read_text_rules()
        if access is not None:
            with Session(p.db) as session:
                now = self.clock.now_ms()
                sweep(session, p.text, access.allowed, now, only, access.left_out)

    def _read_text_rules(self) -> TextAccess | None:
        """One at a time: an older answer must not overwrite a newer one."""
        p = self.parts
        if p.db is None or p.text_access is None:
            return None
        with self._text_rules, Session(p.db) as session:
            p.text_access.update(folders(session), files_left_out(session))
        return p.text_access

    def text_changed(self, public_id: str | None = None) -> None:
        """Use the new folders, or the answer about this one file, and remove at once what
        may not be kept any more (P6)."""
        p = self.parts
        if not self._running or p.db is None:
            raise MagnetError("Magnet is not running")
        only = None
        if public_id is not None:
            with Session(p.db) as session:
                wanted = select(FileRow.id).where(FileRow.public_id == public_id)
                only = list(session.scalars(wanted))
        try:
            self._sweep_text(only)
        except MagnetError as exc:
            self._next_sweep = time.monotonic() + TEXT_RETRY_S
            raise MagnetError(
                "this counts from now on, but the text that was read is still there; "
                "Magnet tries again in a minute"
            ) from exc

    def forget_text(self) -> None:
        """Delete the text of all files and turn all folders off: otherwise it would be back
        in minutes (D68)."""
        p = self.parts
        if not self._running or p.text is None:
            raise MagnetError("Magnet is not running")
        self.write(turn_all_off)
        self._read_text_rules()
        p.text.clear()

    def text_stats(self) -> TextStats | None:
        return self.parts.texts.stats if self.parts.texts is not None else None

    def forget(self, *, everything: bool) -> None:
        """Delete the recorded activity, or everything (D49), also from the backups (D59)."""
        with self._changing:
            p = self.parts
            if not self._running or p.db is None or p.queue is None:
                raise MagnetError("Magnet is not running")
            db = p.db
            if everything:
                # The files on the disk are then as on the first day: known, not new.
                self._restart_files(None, lambda: self._forget(everything=True))
            else:
                self._forget(everything=False)
            if p.history is not None:
                p.history.clear()
            try:
                if not p.queue.alone(lambda: empty_wal(db)):
                    log.warning("a reader kept the deleted rows in the log file for now")
                if p.safety is not None:
                    p.safety.start_over()
            finally:
                if p.collector is not None:  # last: the window in front is news from here on
                    p.collector.start_over()
        self._write_status()

    def _forget(self, *, everything: bool, begin: bool = True) -> None:
        if begin:
            now = self.clock.now_ms()
            self.write(
                lambda s: engine_state.record_forgetting(s, everything=everything, now_ms=now)
            )
        # The folders are turned off too: otherwise the text would be back in minutes.
        self.write(turn_all_off)
        if everything:
            self.write(forget_files)
        self._read_text_rules()
        if self.parts.text is not None:
            self.parts.text.clear()
        forget(self.write, everything=everything)
        self.write(engine_state.record_forgotten)

    def _finish_forgetting(self) -> None:
        """Magnet ended while the history was deleted, and nothing was recorded since then.
        The copies follow in the first round of ``SafetyJob``."""
        p = self.parts
        if p.db is None or p.queue is None:
            return
        db = p.db
        with Session(db) as session:
            what = engine_state.get(session, engine_state.FORGETTING)
        if what is not None:
            log.warning("deleting the history was cut off: it is finished now")
            self._forget(everything=what == "everything", begin=False)
            p.queue.alone(lambda: empty_wal(db))

    def write(self, work: Callable[[Session], T]) -> T:
        """Run ``work`` on the single writer, as one transaction, and wait for it."""
        if self.parts.queue is None:
            raise MagnetError("Magnet is not running")
        return self.parts.queue.call(work)

    # ------------------------------------------------------------ stop

    def stop(self, *, clean: bool = True) -> None:
        with self._changing:
            self._stop(clean=clean)

    def _stop(self, *, clean: bool) -> None:
        if not self._running:
            return
        p = self.parts
        self._clean_stop = clean
        steps: list[tuple[str, Callable[[], object]]] = []
        if p.hooks is not None:
            steps.append(("hooks", p.hooks.stop))
        if p.hashes is not None:
            steps.append(("hashes", p.hashes.cancel))
        if p.texts is not None:
            steps.append(("reading text", p.texts.cancel))
        for t in reversed(p.threads):
            steps.append((f"thread {id(t)}", t.stop))
        if p.texts is not None:
            steps.append(("reading processes", p.texts.close))
        steps += self._file_stops()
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
