"""Write commands from the CLI while the engine runs (architecture D6, D20).

Only the engine writes the database. The CLI hands its request over as a file,
``<data_dir>/commands/<id>.json``: that also works when the web page does not run, and
needs no login (D45). The engine looks once a second, claims a request by renaming it,
runs it on the writer queue and puts the answer in ``<id>.answer``. With the engine
stopped, the CLI takes ``magnet.lock`` and runs the same code itself.

A claimed request is always answered. One the engine has not claimed can be taken
back by the CLI, so "not done" in an error message is true. The engine renews the time of
the claimed file after every step of a long command: the CLI waits as long as that goes on.
"""

from __future__ import annotations

import contextlib
import json
import os
import time
import uuid
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from magnet.attribution import AttributionSettings
from magnet.core.clock import Clock
from magnet.core.config import Settings
from magnet.core.errors import DatabaseError, MagnetError
from magnet.core.logging import get_logger
from magnet.database import migrate
from magnet.database.engine import create_db_engine
from magnet.database.lock import LockHeldError, WriteLock
from magnet.database.write_queue import WriteQueue
from magnet.engine.reattribute import Write, in_steps
from magnet.projects import merge, registry, repositories, roots

log = get_logger(__name__)

FOLDER = "commands"
STALE_S = 60.0  # left by a CLI that was closed: never run it later by surprise
CLAIM_TIMEOUT_S = 10.0
ANSWER_TIMEOUT_S = 40.0  # for one step; longer than the writer's own 30 s timeout


def _change(data: dict[str, Any]) -> registry.ProjectChange:
    change = registry.ProjectChange(**data)
    change.add_paths = [(p, serial) for p, serial in change.add_paths]  # JSON has no tuples
    return change


def execute(write: Write, request: dict[str, Any], now_ms: int) -> int:
    if request["op"] == "reattribute":
        from magnet.attribution.decision import MagnetEngine

        data = request["change"]
        return in_steps(
            write,
            MagnetEngine(),
            idle_threshold_ms=data["idle_threshold_ms"],
            now_ms=now_ms,
            everything=data["everything"],
            settings=AttributionSettings(**data.get("settings", {})),
        )
    return write(lambda session: _change_projects(session, request, now_ms))


def _change_projects(session: Session, request: dict[str, Any], now_ms: int) -> int:
    if request["op"] == "project_repositories":
        found = {
            project: [repositories.FoundRepository(**r) for r in rows]
            for project, rows in request["change"]["projects"].items()
        }
        repositories.store(session, repositories.RepositoryScan(found))
        return 0
    data = request["change"]
    if request["op"] == "project_merge":
        return merge.merge(session, data["source"], data["into"], now_ms)
    if request["op"] == "project_root_add":
        roots.add_root(session, data["path"], data["depth"], now_ms)
        return 0
    if request["op"] == "project_root_remove":
        roots.remove_root(session, data["path"])
        return 0
    if request["op"] == "project_ignore":
        roots.set_ignored(session, data["path"], data["ignore"])
        return 0
    change = _change(data)
    if request["op"] == "project_add":
        return registry.add(session, change, now_ms)
    if request["op"] == "project_edit":
        return registry.edit(session, request["ref"], change, now_ms)
    raise MagnetError(f"unknown command {request['op']!r}")


# ------------------------------------------------------------------ engine side


class CommandInbox:
    def __init__(self, data_dir: Path, queue: WriteQueue, clock: Clock) -> None:
        self._folder = data_dir / FOLDER
        self._queue = queue
        self._clock = clock

    def process(self) -> None:
        """Run every waiting request (called once a second by housekeeping)."""
        if not self._folder.is_dir():
            return
        for path in sorted(self._folder.iterdir()):
            try:
                if time.time() - path.stat().st_mtime > STALE_S:
                    path.unlink()
                elif path.suffix == ".json":
                    self._run(path.rename(path.with_suffix(".claimed")))
            except FileNotFoundError:
                continue  # taken back by the CLI
            except OSError:
                log.warning("command file not handled", exc_info=True)

    def _run(self, claimed: Path) -> None:
        def write[T](work: Callable[[Session], T]) -> T:
            result = self._queue.call(work)
            with contextlib.suppress(OSError):
                os.utime(claimed)
            return result

        try:
            request = json.loads(claimed.read_text(encoding="utf-8"))
            answer: dict[str, Any] = {"id": execute(write, request, self._clock.now_ms())}
        except MagnetError as exc:
            answer = {"error": str(exc)}
        except Exception as exc:
            log.exception("command failed")
            answer = {"error": f"the engine could not do it ({type(exc).__name__}, see its log)"}
        _write(claimed.with_suffix(".answer"), answer)
        claimed.unlink(missing_ok=True)


def _write(path: Path, data: dict[str, Any]) -> None:
    """Atomic: the other side never sees a half-written file."""
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


# ------------------------------------------------------------------ CLI side


def submit(
    settings: Settings,
    clock: Clock,
    op: str,
    change: registry.ProjectChange | repositories.RepositoryScan | dict[str, Any],
    ref: str | None = None,
    *,
    needs_revision: str = "",
    claim_timeout_s: float = CLAIM_TIMEOUT_S,
) -> int:
    """Run the command, directly or through the running engine. Returns the project id.

    ``needs_revision``: refuse if the running engine is older than these tables.
    """
    data = change if isinstance(change, dict) else asdict(change)
    request: dict[str, Any] = {"op": op, "ref": ref, "change": data}
    try:
        with WriteLock(settings.data_dir):
            migrate.upgrade(settings.db_path)
            db = create_db_engine(settings.db_path)
            try:
                with Session(db) as session, session.begin():

                    def write[T](work: Callable[[Session], T]) -> T:
                        return work(session)

                    return execute(write, request, clock.now_ms())
            finally:
                db.dispose()
    except LockHeldError:
        if (migrate.current_revision(settings.db_path) or "") < needs_revision:
            raise DatabaseError(
                "the running Magnet engine is an older version: restart it (or sign in again)"
            ) from None
        return _ask_engine(settings.data_dir / FOLDER, request, claim_timeout_s)


def _ask_engine(folder: Path, request: dict[str, Any], claim_timeout_s: float) -> int:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{uuid.uuid4().hex}.json"
    answer_path = path.with_suffix(".answer")
    _write(path, request)
    if not _wait(lambda: not path.exists(), claim_timeout_s):
        try:
            path.unlink()
        except OSError:
            pass  # claimed at the last moment: wait for the answer below
        else:
            if any(folder.glob("*.claimed")):
                raise DatabaseError(
                    "the Magnet engine is busy with another command; nothing was changed. "
                    "Try again in a minute."
                )
            raise DatabaseError(
                "the Magnet engine did not answer; nothing was changed. "
                "If Magnet was just updated, restart the engine (or sign in again)."
            )
    claimed = path.with_suffix(".claimed")
    if not _wait(answer_path.exists, ANSWER_TIMEOUT_S, lambda: _changed_at(claimed)):
        raise DatabaseError("no answer from the engine; check with: magnet project list")
    answer = json.loads(answer_path.read_text(encoding="utf-8"))
    with contextlib.suppress(OSError):
        answer_path.unlink()
    if "error" in answer:
        raise MagnetError(answer["error"])
    return int(answer["id"])


def _changed_at(path: Path) -> int:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return 0


def _wait(
    done: Callable[[], bool], timeout_s: float, progress: Callable[[], int] = lambda: 0
) -> bool:
    """Until ``done``, at most ``timeout_s`` after the last time ``progress`` changed."""
    last, deadline = progress(), time.monotonic() + timeout_s
    while not done():
        if (now := progress()) != last:
            last, deadline = now, time.monotonic() + timeout_s
        elif time.monotonic() > deadline:
            return False
        time.sleep(0.05)
    return True
