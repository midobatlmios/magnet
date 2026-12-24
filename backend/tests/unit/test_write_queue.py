"""M1.2: single-writer queue."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator

import pytest
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from magnet.core.logging import correlation, get_correlation_id
from magnet.database.engine import empty_wal
from magnet.database.models import ContextEvent, ContextLogRow, EngineStateRow
from magnet.database.write_queue import WriteQueue, WriterStoppedError


@pytest.fixture
def wq(engine: Engine) -> Iterator[WriteQueue]:
    q = WriteQueue(engine).start()
    yield q
    q.stop()


def insert_ctx(ts: int, pid: int | None = None) -> Callable[[Session], int]:
    def cmd(s: Session) -> int:
        row = ContextLogRow(ts=ts, event=ContextEvent.POLL, pid=pid)
        s.add(row)
        s.flush()
        return row.id

    return cmd


def count(engine: Engine) -> int:
    with Session(engine) as s:
        return s.scalar(select(func.count()).select_from(ContextLogRow)) or 0


def test_result_returned_after_commit(wq: WriteQueue, engine: Engine) -> None:
    row_id = wq.call(insert_ctx(1))
    assert isinstance(row_id, int)
    # visible from a different connection => committed before the future resolved
    assert count(engine) == 1


def test_commands_run_only_on_writer_thread(wq: WriteQueue) -> None:
    seen: set[int] = set()

    def cmd(_s: Session) -> None:
        seen.add(threading.get_ident())

    futures = [wq.submit(cmd) for _ in range(50)]
    for f in futures:
        f.result(10)
    assert seen == {wq.thread_id}
    assert threading.get_ident() not in seen


def test_concurrent_producers_keep_per_producer_order(wq: WriteQueue, engine: Engine) -> None:
    producers, per_producer = 8, 250

    def produce(pid: int) -> None:
        for i in range(per_producer):
            wq.submit(insert_ctx(ts=i, pid=pid))

    threads = [threading.Thread(target=produce, args=(p,)) for p in range(producers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    wq.call(lambda _s: None)  # barrier: everything before it has committed

    with Session(engine) as s:
        rows = s.execute(select(ContextLogRow.pid, ContextLogRow.ts).order_by(ContextLogRow.id))
        by_producer: dict[int | None, list[int]] = {}
        for pid, ts in rows:
            by_producer.setdefault(pid, []).append(ts)
    assert len(by_producer) == producers
    for seq in by_producer.values():
        assert seq == list(range(per_producer))  # every item, in submission order
    assert wq.stats.batches < producers * per_producer  # batching actually happened


def test_failing_command_is_isolated(wq: WriteQueue, engine: Engine) -> None:
    def boom(s: Session) -> None:
        s.add(ContextLogRow(ts=99, event=ContextEvent.POLL))
        s.flush()
        raise ValueError("bad command")

    before = wq.submit(insert_ctx(1))
    bad = wq.submit(boom)
    after = wq.submit(insert_ctx(2))
    assert isinstance(before.result(10), int)
    assert isinstance(after.result(10), int)
    with pytest.raises(ValueError, match="bad command"):
        bad.result(10)
    with Session(engine) as s:
        assert sorted(s.scalars(select(ContextLogRow.ts))) == [1, 2]  # ts=99 rolled back
    assert wq.stats.failed == 1


def test_constraint_violation_is_isolated(wq: WriteQueue, engine: Engine) -> None:
    def dup(s: Session) -> None:
        s.add(EngineStateRow(key="k", value="2"))
        s.flush()

    wq.call(lambda s: s.add(EngineStateRow(key="k", value="1")))
    f_dup = wq.submit(dup)
    f_ok = wq.submit(insert_ctx(5))
    with pytest.raises(Exception, match="UNIQUE"):
        f_dup.result(10)
    assert isinstance(f_ok.result(10), int)
    with Session(engine) as s:
        assert s.get(EngineStateRow, "k").value == "1"  # type: ignore[union-attr]


def test_stop_drains_everything_queued(engine: Engine) -> None:
    q = WriteQueue(engine, batch_size=50).start()
    futures = [q.submit(insert_ctx(i)) for i in range(2_000)]
    q.stop()
    assert all(f.done() and f.exception() is None for f in futures)
    assert count(engine) == 2_000
    assert q.stats.committed == 2_000
    assert not q.is_alive


def test_submit_after_stop_raises(engine: Engine) -> None:
    q = WriteQueue(engine).start()
    q.stop()
    q.stop()  # idempotent
    with pytest.raises(WriterStoppedError):
        q.submit(insert_ctx(1))


def test_submit_before_start_raises(engine: Engine) -> None:
    with pytest.raises(WriterStoppedError):
        WriteQueue(engine).submit(insert_ctx(1))


def test_cannot_start_twice(engine: Engine) -> None:
    q = WriteQueue(engine).start()
    try:
        with pytest.raises(RuntimeError):
            q.start()
    finally:
        q.stop()


def test_context_manager(engine: Engine) -> None:
    with WriteQueue(engine) as q:
        q.submit(insert_ctx(1))
    assert count(engine) == 1


def test_correlation_id_reaches_writer(wq: WriteQueue) -> None:
    with correlation("file-42"):
        seen = wq.call(lambda _s: get_correlation_id())
    assert seen == "file-42"


def test_cancelled_command_never_runs(engine: Engine) -> None:
    gate = threading.Event()
    ran: list[int] = []
    q = WriteQueue(engine, batch_size=1).start()
    try:
        blocker = q.submit(lambda _s: gate.wait(10))
        victim = q.submit(lambda _s: ran.append(1))
        assert victim.cancel()
        gate.set()
        blocker.result(10)
    finally:
        q.stop()
    assert ran == []


def test_bad_batch_size() -> None:
    with pytest.raises(ValueError):
        WriteQueue(None, batch_size=0)  # type: ignore[arg-type]


# ------------------------------------------------------------------ alone (M6.5)


def test_alone_is_between_two_transactions(wq: WriteQueue, engine: Engine) -> None:
    """In its place in the order: what was submitted before is committed, what comes later
    waits."""
    seen: list[object] = []
    hold, started = threading.Event(), threading.Event()

    def first(s: Session) -> None:
        started.set()
        hold.wait(10)
        insert_ctx(1)(s)

    def work() -> int:
        with engine.connect() as c:  # another connection sees only what is committed
            seen.append(c.execute(select(func.count()).select_from(ContextLogRow)).scalar())
        return threading.get_ident()

    wq.submit(first)
    started.wait(10)
    wq.submit(insert_ctx(2))
    results: list[int] = []
    waiting = threading.Thread(target=lambda: results.append(wq.alone(work)))
    waiting.start()
    while wq.pending() < 2:
        pass
    last = wq.submit(insert_ctx(3))
    hold.set()
    last.result(10)
    waiting.join(10)
    assert seen == [2] and results == [wq.thread_id] and count(engine) == 3


def test_alone_passes_on_a_failure_and_the_writer_lives(wq: WriteQueue, engine: Engine) -> None:
    def work() -> None:
        raise ValueError("no")

    with pytest.raises(ValueError, match="no"):
        wq.alone(work)
    assert wq.call(insert_ctx(1)) and wq.stats.failed == 0


def test_no_write_is_lost_while_the_log_is_emptied(wq: WriteQueue, engine: Engine) -> None:
    """Most commands read before they write. A checkpoint on another thread made SQLite give
    up on them ("database is locked")."""

    def read_then_write(s: Session) -> None:
        s.scalar(select(func.count()).select_from(ContextLogRow))
        time.sleep(0.002)
        s.add(ContextLogRow(ts=1, event=ContextEvent.POLL))

    done = threading.Event()
    emptied: list[bool] = []

    def keep_emptying() -> None:
        while not done.is_set():
            emptied.append(wq.alone(lambda: empty_wal(engine)))

    other = threading.Thread(target=keep_emptying)
    other.start()
    futures = [wq.submit(read_then_write) for _ in range(300)]
    for f in futures:
        f.result(30)
    done.set()
    other.join(10)
    assert count(engine) == 300 and wq.stats.failed == 0 and len(emptied) > 1 and all(emptied)
