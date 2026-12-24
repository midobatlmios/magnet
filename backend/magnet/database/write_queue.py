"""The single database writer (spec §9 "one writer", architecture §1).

Every write in the engine goes through one ``WriteQueue``. Producers (collectors,
the file pipeline, API and tray commands) call ``submit`` with a *command*: a
function that receives a ``Session`` and does its writes. One background thread
runs commands strictly in submission order.

Batching: the writer drains up to ``batch_size`` waiting commands into one
transaction, and runs each command inside its own SAVEPOINT. A failing command
is rolled back alone and its future gets the exception; the others still commit.
A command's future resolves only after its transaction has committed, so a
caller that waits on it can rely on the data being durable.

Maintenance that locks the whole database (``alone``) runs on the same thread, between two
transactions. From another thread it can lock out a command that has read and wants to
write; SQLite then gives up on the command at once, and its write is lost (found in M6.5).

Shutdown is clean: ``stop()`` processes everything submitted before it, then
the thread exits. Nothing queued before ``stop()`` is lost.
"""

from __future__ import annotations

import contextvars
import queue
import threading
from collections.abc import Callable, Iterable
from concurrent.futures import Future
from dataclasses import dataclass, field
from itertools import groupby
from typing import Any, Final, cast

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from magnet.core.errors import DatabaseError
from magnet.core.logging import get_logger

log = get_logger(__name__)

type WriteCommand[T] = Callable[[Session], T]


class WriterStoppedError(DatabaseError):
    """The writer is stopped or has died; nothing more can be submitted."""


class WriteQueueFullError(DatabaseError):
    """The queue stayed full for longer than the submit timeout."""


@dataclass(slots=True)
class _Item:
    command: WriteCommand[Any]
    future: Future[Any]
    alone: bool = False  # outside of any transaction; ``command`` ignores its session
    context: contextvars.Context = field(default_factory=contextvars.copy_context)


_STOP: Final = object()


@dataclass(slots=True)
class WriterStats:
    committed: int = 0  # commands whose transaction committed
    failed: int = 0  # commands that raised (rolled back alone)
    batches: int = 0
    last_error: str | None = None


class WriteQueue:
    """Runs write commands on one thread, in order, in batched transactions."""

    def __init__(
        self,
        engine: Engine,
        *,
        batch_size: int = 200,
        max_pending: int = 10_000,
        submit_timeout_s: float = 5.0,
        name: str = "magnet-writer",
    ) -> None:
        if batch_size < 1:
            raise ValueError("batch_size must be >= 1")
        self._engine = engine
        self._batch_size = batch_size
        self._submit_timeout = submit_timeout_s
        self._queue: queue.Queue[_Item | object] = queue.Queue(maxsize=max_pending)
        self._accepting = False
        self._lock = threading.Lock()  # guards _accepting vs. stop()
        self._thread = threading.Thread(target=self._run, name=name, daemon=True)
        self.stats = WriterStats()

    # ------------------------------------------------------------ lifecycle

    def start(self) -> WriteQueue:
        with self._lock:
            if self._thread.is_alive() or self._thread.ident is not None:
                raise RuntimeError("WriteQueue can only be started once")
            self._accepting = True
            self._thread.start()
        log.info("writer started")
        return self

    def stop(self, timeout_s: float | None = 30.0) -> None:
        """Stop accepting work, finish everything already queued, then join."""
        with self._lock:
            if not self._accepting:
                return
            self._accepting = False
            self._queue.put(_STOP)  # blocks if full; the writer is draining it
        self._thread.join(timeout_s)
        if self._thread.is_alive():
            raise DatabaseError(f"writer did not stop within {timeout_s}s")
        log.info(
            "writer stopped",
            extra={"committed": self.stats.committed, "failed": self.stats.failed},
        )

    def __enter__(self) -> WriteQueue:
        return self.start()

    def __exit__(self, *_exc: object) -> None:
        self.stop()

    @property
    def is_alive(self) -> bool:
        return self._thread.is_alive()

    @property
    def thread_id(self) -> int | None:
        return self._thread.ident

    def pending(self) -> int:
        return self._queue.qsize()

    # ------------------------------------------------------------ producers

    def submit[T](self, command: WriteCommand[T]) -> Future[T]:
        """Queue ``command``; returns a future resolved after its commit.

        Thread-safe. The caller's context variables (e.g. the logging correlation
        ID) are carried to the writer thread.
        """
        return self._put(_Item(command=command, future=Future()))

    def alone[T](self, work: Callable[[], T], timeout_s: float | None = 30.0) -> T:
        """Run ``work`` on the writer thread while no transaction is open, and wait for it.
        Commands submitted meanwhile wait in the queue."""
        item = _Item(command=lambda _session: work(), future=Future(), alone=True)
        return cast(T, self._put(item).result(timeout_s))

    def _put(self, item: _Item) -> Future[Any]:
        with self._lock:
            if not self._accepting or not self._thread.is_alive():
                raise WriterStoppedError("write queue is not running")
            try:
                self._queue.put(item, timeout=self._submit_timeout)
            except queue.Full as exc:
                raise WriteQueueFullError(
                    f"write queue full ({self._queue.maxsize} pending) for {self._submit_timeout}s"
                ) from exc
        return item.future

    def call[T](self, command: WriteCommand[T], timeout_s: float | None = 30.0) -> T:
        """Submit and wait for the result (re-raises the command's exception)."""
        return self.submit(command).result(timeout_s)

    # ------------------------------------------------------------ writer thread

    def _run(self) -> None:
        stopping = False
        try:
            while not stopping:
                first = self._queue.get()
                if first is _STOP:
                    break
                batch: list[_Item] = [first]  # type: ignore[list-item]
                while len(batch) < self._batch_size:
                    try:
                        nxt = self._queue.get_nowait()
                    except queue.Empty:
                        break
                    if nxt is _STOP:
                        stopping = True
                        break
                    batch.append(nxt)  # type: ignore[arg-type]
                for alone, items in groupby(batch, key=lambda item: item.alone):
                    if alone:
                        self._run_alone(items)
                    else:
                        self._run_batch(list(items))
        except BaseException as exc:  # pragma: no cover - defensive: thread must not die silently
            self.stats.last_error = repr(exc)
            log.critical("writer thread crashed", exc_info=True)
            with self._lock:
                self._accepting = False
            self._fail_remaining(WriterStoppedError(f"writer crashed: {exc!r}"))
            raise

    def _run_alone(self, items: Iterable[_Item]) -> None:
        for item in items:
            if not item.future.set_running_or_notify_cancel():
                continue
            try:
                result = item.context.run(item.command, None)  # type: ignore[arg-type]
            except Exception as exc:
                item.future.set_exception(exc)
            else:
                item.future.set_result(result)

    def _run_batch(self, batch: list[_Item]) -> None:
        outcomes: list[tuple[_Item, bool, Any]] = []
        try:
            with Session(self._engine, expire_on_commit=False) as session, session.begin():
                for item in batch:
                    if not item.future.set_running_or_notify_cancel():
                        continue  # cancelled before it ran
                    try:
                        with session.begin_nested():
                            result = item.context.run(item.command, session)
                        outcomes.append((item, True, result))
                    except Exception as exc:
                        outcomes.append((item, False, exc))
        except Exception as exc:
            # The transaction itself failed (e.g. commit error): nothing in it was saved.
            self.stats.failed += len(batch)
            self.stats.last_error = repr(exc)
            log.error("write batch failed to commit", exc_info=True)
            err = DatabaseError(f"write batch failed: {exc}")
            for item in batch:
                if not item.future.done():
                    item.future.set_exception(err)
            return

        self.stats.batches += 1
        for item, ok, value in outcomes:
            if ok:
                self.stats.committed += 1
                item.future.set_result(value)
            else:
                self.stats.failed += 1
                self.stats.last_error = repr(value)
                log.warning(
                    "write command failed and was rolled back",
                    extra={"error": type(value).__name__},
                )
                item.future.set_exception(value)

    def _fail_remaining(self, err: Exception) -> None:  # pragma: no cover - crash path
        while True:
            try:
                item = self._queue.get_nowait()
            except queue.Empty:
                return
            if isinstance(item, _Item) and not item.future.done():
                item.future.set_exception(err)
