"""The search index: what a file can be found by (spec §7, §9; roadmap M4.1, D39, D42).

One ``file_search`` row per file:

- ``names``: its name at arrival and, after a rename, its name now (one per line);
- ``title``: the window in front when it arrived (for a screenshot, the window captured),
  with the time it was seen, so title retention can clear it (D2a);
- ``app``: the process of that same window, in lower case;
- ``domains``: the hosts it came from, without ``www.`` (one per line).

Database triggers copy the names, title and domains into the full-text table
``file_search_fts``, so nothing else ever writes there.

``update`` runs in the transaction that records a file. ``SearchIndexJob`` adds the files
that have no row yet: those recorded before the index existed, or whose update failed.
"""

from __future__ import annotations

import json
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import PureWindowsPath
from urllib.parse import urlsplit

from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

from magnet.core.logging import get_logger
from magnet.database.models import FileEventSource, OriginSource
from magnet.database.write_queue import WriteQueue

log = get_logger(__name__)

INDEX_INTERVAL_S = 3_600.0
BATCH_SIZE = 200  # files per transaction: short, so live records never wait long

_FILE = "SELECT original_name, current_path, first_seen_at FROM files WHERE id = ?"
_ORIGINS = (
    "SELECT source, host_url, referrer_url, tab_url, raw_json FROM file_origins "
    "WHERE file_id = ? ORDER BY id"
)
_FIRST_SOURCE = "SELECT source FROM file_events WHERE file_id = ? ORDER BY id LIMIT 1"
# After an engine start or stop, a pause or a sleep nobody knows what is in front until
# the next window record (as in attribution, D32), so those records are looked at too.
_LAST_WINDOW = (
    "SELECT process_name, window_title, ts FROM context_log WHERE ts <= ? AND event IN "
    "('foreground', 'title_change', 'poll', 'engine_start', 'engine_stop', 'paused', "
    "'unpaused', 'suspend', 'resume') ORDER BY ts DESC, id DESC LIMIT 1"
)
_MISSING = (
    "SELECT f.id FROM files AS f LEFT JOIN file_search AS s ON s.file_id = f.id "
    "WHERE s.file_id IS NULL ORDER BY f.id LIMIT ?"
)


def _lines(values: Iterable[str | None]) -> str:
    """Different values, in order, one per line: a search never matches across two."""
    return "\n".join(dict.fromkeys(unicodedata.normalize("NFC", v) for v in values if v))


def _host(url: str | None) -> str | None:
    if not url:
        return None
    text = url.strip()
    try:
        host = urlsplit(text if "//" in text else f"https://{text}").hostname
    except ValueError:
        return None
    return host.casefold().removeprefix("www.") if host else None


@dataclass(frozen=True, slots=True)
class _Window:
    app: str | None = None
    title: str | None = None
    title_at: int | None = None  # set together with the title


def _window(app: object, title: object, ts: int) -> _Window:
    known_app = app.casefold() if isinstance(app, str) and app else None
    if isinstance(title, str) and title:
        return _Window(known_app, title, ts)
    return _Window(known_app)


def _window_at_arrival(
    conn: Connection, file_id: int, arrived_at: int, screenshot: str | None, is_screenshot: bool
) -> _Window:
    """The window in front at arrival. Unknown unless the file arrived live."""
    if is_screenshot:
        try:
            raw = json.loads(screenshot or "")
        except ValueError:
            return _Window()
        if not isinstance(raw, dict):
            return _Window()
        seen_at = int(raw.get("context_at_ms") or arrived_at)
        return _window(raw.get("process_name"), raw.get("window_title"), seen_at)
    source = conn.exec_driver_sql(_FIRST_SOURCE, (file_id,)).scalar()
    if source != FileEventSource.WATCHER.value:
        return _Window()
    last = conn.exec_driver_sql(_LAST_WINDOW, (arrived_at,)).first()
    return _Window() if last is None else _window(*last)


def update(session: Session, file_id: int) -> bool:
    """Bring one file's row up to date. True if something was written.

    The window is set once, when the row is made: later changes do not move the arrival.
    """
    session.flush()  # earlier ORM changes in this transaction must be visible to SQL
    conn = session.connection()
    file = conn.exec_driver_sql(_FILE, (file_id,)).first()
    if file is None:
        return False
    original_name, current_path, arrived_at = file
    origins = conn.exec_driver_sql(_ORIGINS, (file_id,)).all()
    names = _lines((original_name, PureWindowsPath(current_path).name))
    domains = _lines(_host(url) for o in origins for url in o[1:4])
    known = conn.exec_driver_sql(
        "SELECT names, domains FROM file_search WHERE file_id = ?", (file_id,)
    ).first()
    if known is not None:
        if tuple(known) == (names, domains):
            return False
        conn.exec_driver_sql(
            "UPDATE file_search SET names = ?, domains = ? WHERE file_id = ?",
            (names, domains, file_id),
        )
        return True
    shots = [o[4] for o in origins if o[0] == OriginSource.SCREENSHOT.value]
    window = _window_at_arrival(
        conn, file_id, arrived_at, shots[0] if shots else None, is_screenshot=bool(shots)
    )
    conn.exec_driver_sql(
        "INSERT INTO file_search (file_id, names, title, title_at, domains, app) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (file_id, names, window.title, window.title_at, domains, window.app),
    )
    return True


def add_missing(session: Session, limit: int = BATCH_SIZE) -> int:
    """Index up to ``limit`` files that have no row yet. Returns how many."""
    ids = session.connection().exec_driver_sql(_MISSING, (limit,)).scalars().all()
    for file_id in ids:
        update(session, file_id)
    return len(ids)


class SearchIndexJob:
    """Runs ``add_missing`` through the write queue until none is left (at start, then
    hourly)."""

    def __init__(self, queue: WriteQueue, *, batch_size: int = BATCH_SIZE) -> None:
        self._queue = queue
        self._batch = batch_size

    def run(self) -> int:
        total = 0
        while True:
            n = self._queue.call(lambda s: add_missing(s, self._batch))
            total += n
            if n < self._batch:
                break
        if total:
            log.info("search index filled", extra={"files": total})
        return total
