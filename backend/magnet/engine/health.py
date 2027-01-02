"""Collector health snapshot, written by the engine to ``<data_dir>/status.json``.

``magnet status`` runs in another process and must also work when the web page does not
(D45), so the engine publishes its in-memory counters to a small file every
``STATUS_INTERVAL_S`` seconds, at start, and once more at stop (``stopped: true``).
The file is replaced atomically, so a reader never sees half of it.

Contents are counters, thread liveness and last errors — no window titles, no
file paths of observed files (only the watched folder roots). The first web page
shows the same file.
"""

from __future__ import annotations

import json
import os
import threading
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from magnet.core.files import when_free
from magnet.core.logging import get_logger, hide_paths

if TYPE_CHECKING:
    from magnet.engine.engine import EngineParts

log = get_logger(__name__)

STATUS_FILE_NAME = "status.json"
STATUS_INTERVAL_S = 10.0
SNAPSHOT_VERSION = 1
_writing = threading.Lock()


def _stats(obj: object) -> dict[str, Any]:
    return asdict(obj) if is_dataclass(obj) and not isinstance(obj, type) else {}


def snapshot(
    parts: EngineParts,
    *,
    now_ms: int,
    started_at_ms: int | None,
    stopped: bool = False,
) -> dict[str, Any]:
    """The engine's health as plain JSON-ready data."""
    p = parts
    components: dict[str, dict[str, Any]] = {}
    if p.queue is not None:
        components["writer"] = {
            "alive": p.queue.is_alive,
            "pending": p.queue.pending(),
            **_stats(p.queue.stats),
        }
    if p.collector is not None:
        components["window_collector"] = {
            "alive": True,  # driven by the poll thread and hooks, listed under threads
            "hooks": p.hooks is not None and p.hooks.is_alive,
            **_stats(p.collector.health),
        }
    if p.idle is not None:
        components["idle"] = {"alive": True, **_stats(p.idle.health)}
    if p.watcher is not None and p.processor is not None:
        components["file_watcher"] = {"alive": p.watcher.is_alive, **_stats(p.processor.health)}
    if p.rescanner is not None:
        components["rescanner"] = {"alive": p.rescanner.is_alive, **_stats(p.rescanner.stats)}
    if p.gate is not None:
        components["stability_gate"] = {
            "alive": True,
            "waiting": len(p.gate.waiting_paths()),
            **_stats(p.gate.stats),
        }
    if p.tracker is not None:
        components["downloads"] = {
            "alive": True,
            "pending": len(p.tracker.pending()),
            **_stats(p.tracker.stats),
        }
    if p.pipeline is not None:
        components["pipeline"] = {"alive": True, **_stats(p.pipeline.stats)}
    if p.hashes is not None:
        matched = p.moved.matched if p.moved is not None else 0
        components["hashes"] = {"alive": True, **_stats(p.hashes.stats), "matched": matched}
    if p.texts is not None:
        components["text"] = {"alive": True, **_stats(p.texts.stats)}
    if p.retention is not None:
        r = p.retention.last_result
        components["retention"] = {
            "alive": True,
            "last_run_ms": p.retention.last_run_ms,
            "context_titles": r.context_titles if r else None,
            "screenshot_titles": r.screenshot_titles if r else None,
            "decision_titles": r.decision_titles if r else None,
            "search_titles": r.search_titles if r else None,
        }
    if p.safety is not None:
        k = p.safety.stats
        components["database_file"] = {
            "alive": k.problem is None,
            "last_error": k.problem,
            "checked_ms": k.checked_ms,
        }
        components["backups"] = {
            "alive": True,
            "kept": k.kept,
            "newest": k.newest,
            "bytes": k.bytes,
            "errors": k.errors,
            "last_error": k.last_error,
        }
    for name, state in list(p.companions.items()):
        try:
            components[name] = state()
        except Exception as exc:  # it must not cost us the health of everything else
            components[name] = {"alive": False, "last_error": type(exc).__name__}
    threads = [
        {
            "name": t.name,
            "alive": t.is_alive,
            "runs": t.runs,
            "errors": t.errors,
            "last_error": t.last_error,
        }
        for t in p.threads
    ]
    for part in (*components.values(), *threads):
        if part.get("last_error"):
            part["last_error"] = hide_paths(str(part["last_error"]))  # Windows names the file
    return {
        "version": SNAPSHOT_VERSION,
        "pid": os.getpid(),
        "written_at_ms": now_ms,
        "started_at_ms": started_at_ms,
        "stopped": stopped,
        "status_interval_s": STATUS_INTERVAL_S,
        "components": components,
        "threads": threads,
        "folders": [{"name": f.name, "path": str(f.path), "exists": f.exists} for f in p.folders],
        "catch_up": _stats(p.catch_up) if p.catch_up is not None else None,
    }


def status_path(data_dir: Path) -> Path:
    return data_dir / STATUS_FILE_NAME


def write_status(data_dir: Path, data: dict[str, Any]) -> None:
    """Atomic replace: write a temp file next to it, then ``os.replace``."""
    path = status_path(data_dir)
    tmp = path.with_name(path.name + ".tmp")
    with _writing:  # the status thread and the one that starts or stops the engine
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        when_free(lambda: tmp.replace(path))


def read_status(data_dir: Path) -> dict[str, Any] | None:
    """The last snapshot, or None if there is none or it is unreadable."""
    try:
        data = json.loads(status_path(data_dir).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        log.warning("status file unreadable")
        return None
    return data if isinstance(data, dict) else None
