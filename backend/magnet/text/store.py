"""``text.db``: the text of the user's files (D65, D68; roadmap M7.3, rules P5 to P7).

A file of its own beside ``magnet.db``, so that deleted text is not in a backup for another
week. It exists only while there is text in it, and can always be made again: if it is
damaged, it is thrown away.

What was deleted is really gone:

- one text: SQLite writes zeros over freed bytes (``secure_delete``), and so does the
  full-text index, which would otherwise keep old words until it tidies up;
- all of it: zeros over the whole file, then the file goes.

There is no write-ahead log: between two calls nothing is left beside the file, and no
connection is open. Each text belongs to the random public ID of its file. Row numbers of
``magnet.db`` are used again after a deletion or a restore, and a text must never turn up
with another file.

``sweep`` takes out every text that is not allowed or not true any more. It looks only at
how things are now, so it also finishes what a crash cut off.
"""

from __future__ import annotations

import os
import sqlite3
import threading
import unicodedata
from collections.abc import Callable, Iterable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from magnet.core.errors import DatabaseError
from magnet.core.files import when_free
from magnet.core.logging import get_logger
from magnet.database.models import FileRow, FileStatus

log = get_logger(__name__)

FILE_NAME = "text.db"
VERSION = 1  # another one: thrown away and made again
MAX_CHARS = 200_000  # per file, about 60 full pages
KEEP_MISSING_MS = 30 * 86_400_000  # P7
BUSY_TIMEOUT_S = 5.0
_BATCH = 500
_FEW = 10  # above this and 1 % of the texts, a new index is faster (measured in M7.3)
_DAMAGED = {sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB}

_REMOVE = "INSERT INTO words (words, rowid, body) VALUES ('delete', old.id, old.body);"
_ADD = "INSERT INTO words (rowid, body) VALUES (new.id, new.body);"
_ON_REMOVE = f"CREATE TRIGGER removed AFTER DELETE ON texts BEGIN {_REMOVE} END"
# Whole words and their beginnings, without accents. Parts of words, as for file names,
# would find far too much in long texts and need several times the space.
_SCHEMA = (
    "CREATE TABLE texts (id INTEGER PRIMARY KEY, file TEXT NOT NULL UNIQUE, "
    "place TEXT NOT NULL, size INTEGER NOT NULL, modified INTEGER NOT NULL, "
    "read_at INTEGER NOT NULL, cut INTEGER NOT NULL, missing_since INTEGER, body TEXT NOT NULL)",
    "CREATE VIRTUAL TABLE words USING fts5(body, content='texts', content_rowid='id', "
    "tokenize='unicode61 remove_diacritics 2', prefix='2 3')",
    "INSERT INTO words (words, rank) VALUES ('secure-delete', 1)",
    f"CREATE TRIGGER added AFTER INSERT ON texts BEGIN {_ADD} END",
    _ON_REMOVE,
    f"PRAGMA user_version={VERSION}",
)


@dataclass(frozen=True, slots=True)
class FileText:
    """What was read, and what the file was like then."""

    file: str  # public_id
    place: str  # where it really was, links resolved
    size: int
    modified: int
    body: str


@dataclass(frozen=True, slots=True)
class Entry:
    file: str
    place: str
    size: int
    modified: int
    missing_since: int | None


def _clean(body: str) -> str:
    kept = (
        c if c.isprintable() or c in "\n\t" else " " for c in unicodedata.normalize("NFC", body)
    )
    return "".join(kept).strip()


class TextStore:
    """Safe to share between threads; one call at a time."""

    def __init__(self, data_dir: Path) -> None:
        self.path = data_dir / FILE_NAME
        self._lock = threading.Lock()
        self.thrown_away = 0  # times a damaged file was replaced

    # ------------------------------------------------------------ write

    def put(self, text: FileText, now_ms: int) -> None:
        """Keep this text instead of an earlier one of the same file."""
        body = _clean(text.body[: MAX_CHARS + 1])
        cut = len(text.body) > MAX_CHARS
        row = (text.file, text.place, text.size, text.modified, now_ms, cut, body[:MAX_CHARS])

        def work(db: sqlite3.Connection) -> None:
            db.execute("DELETE FROM texts WHERE file = ?", (text.file,))
            db.execute(
                "INSERT INTO texts (file, place, size, modified, read_at, cut, body) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                row,
            )

        self._do(work, None, create=True)

    def drop(self, files: Iterable[str]) -> int:
        """Forget the text of these files. Returns how many had one."""
        wanted = [(f,) for f in files]
        statement = "DELETE FROM texts WHERE file = ?"

        def work(db: sqlite3.Connection) -> int:
            stored = db.execute("SELECT count(*) FROM texts").fetchone()[0]
            if len(wanted) <= max(_FEW, stored // 100):
                return db.executemany(statement, wanted).rowcount
            # Erasing word by word takes 0.1 s per text and more. Instead the index is
            # made anew from the texts that stay; SQLite puts zeros over the old one.
            db.execute("DROP TRIGGER removed")
            count = db.executemany(statement, wanted).rowcount
            db.execute("INSERT INTO words (words) VALUES ('rebuild')")
            db.execute(_ON_REMOVE)
            return count

        return max(0, self._do(work, 0)) if wanted else 0

    def mark_missing(self, since: dict[str, int | None]) -> None:
        rows = [(at, file) for file, at in since.items()]
        if rows:
            statement = "UPDATE texts SET missing_since = ? WHERE file = ?"
            self._do(lambda db: db.executemany(statement, rows) and None, None)

    def clear(self) -> None:
        """Delete all text. Raises if any of it could be left."""
        with self._lock:
            self._clear()

    # ------------------------------------------------------------ read

    def entries(self) -> list[Entry]:
        statement = "SELECT file, place, size, modified, missing_since FROM texts ORDER BY id"
        return self._do(lambda db: [Entry(*row) for row in db.execute(statement)], [])

    def body(self, file: str) -> str | None:
        statement = "SELECT body FROM texts WHERE file = ?"
        row = self._do(lambda db: db.execute(statement, (file,)).fetchone(), None)
        return None if row is None else str(row[0])

    def find(self, words: Iterable[str], limit: int = 1000) -> list[str]:
        """The files with all these words, or words that begin so; the last read first."""
        # In quotes nothing is an operator of the query language.
        terms = ['"' + w.replace('"', '""') + '"*' for w in words if any(map(str.isalnum, w))]
        if not terms:
            return []
        statement = (
            "SELECT t.file FROM words JOIN texts AS t ON t.id = words.rowid "
            "WHERE words MATCH ? ORDER BY t.read_at DESC, t.id DESC LIMIT ?"
        )
        none: list[tuple[str]] = []
        query = (" ".join(terms), limit)
        found = self._do(lambda db: db.execute(statement, query).fetchall(), none)
        return [row[0] for row in found]

    # ------------------------------------------------------------ internals

    def _do[T](
        self, work: Callable[[sqlite3.Connection], T], nothing: T, *, create: bool = False
    ) -> T:
        """Run ``work`` as one transaction. ``nothing``: the answer if there is no text."""
        with self._lock:
            if not create and not self.path.exists():
                return nothing
            try:
                try:
                    with self._open() as db:
                        return work(db)
                except sqlite3.DatabaseError as exc:
                    if getattr(exc, "sqlite_errorcode", 0) & 0xFF not in _DAMAGED:
                        raise
                    log.error("text.db is damaged; it is made again")
                    self.thrown_away += 1
                    self._clear()
                    if not create:
                        return nothing
                    with self._open() as db:
                        return work(db)
            except sqlite3.Error as exc:
                # Its message could quote what was searched for.
                name = getattr(exc, "sqlite_errorname", type(exc).__name__)
                raise DatabaseError(f"text.db could not be used: {name}") from None

    @contextmanager
    def _open(self) -> Iterator[sqlite3.Connection]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, VERSION):
                db.close()
                log.warning("text.db is from another version; it is made again")
                self._clear()
            else:
                with self._transaction(db):
                    if version == 0:
                        self._create(db)
                    yield db
                return
        with closing(self._connect()) as db, self._transaction(db):
            self._create(db)
            yield db

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=BUSY_TIMEOUT_S, isolation_level=None)
        try:
            db.execute("PRAGMA journal_mode=DELETE")
            db.execute("PRAGMA secure_delete=ON")
            db.execute("PRAGMA temp_store=MEMORY")  # no pieces of text in the temp folder
        except BaseException:
            db.close()
            raise
        return db

    @staticmethod
    def _create(db: sqlite3.Connection) -> None:
        for statement in _SCHEMA:
            db.execute(statement)

    @staticmethod
    @contextmanager
    def _transaction(db: sqlite3.Connection) -> Iterator[None]:
        db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise
        db.execute("COMMIT")

    def _clear(self) -> None:
        # The journal first: with it, SQLite would put old pages back.
        for path in (self.path.with_name(FILE_NAME + "-journal"), self.path):
            try:
                _wipe(path)
            except OSError as exc:
                raise DatabaseError("text.db could not be deleted; try again") from exc


def _wipe(path: Path) -> None:
    """Zeros over the whole file, then away with it."""
    if not path.exists():
        return
    with when_free(lambda: path.open("r+b")) as fh:
        left = path.stat().st_size
        while left > 0:
            left -= fh.write(bytes(min(left, 1 << 20)))
        fh.flush()
        os.fsync(fh.fileno())
        fh.truncate(0)
    when_free(lambda: path.unlink(missing_ok=True))


# ------------------------------------------------------------------ what must go


def sweep(session: Session, store: TextStore, allowed: Callable[[str], bool], now_ms: int) -> int:
    """Take out the text of files that are changed, gone, unknown, or not to be read any
    more. ``allowed`` says whether the rules let Magnet read a path. Returns how many."""
    entries = store.entries()
    gone: list[str] = []
    missing: dict[str, int | None] = {}
    for start in range(0, len(entries), _BATCH):
        some = entries[start : start + _BATCH]
        rows = session.execute(
            select(
                FileRow.public_id,
                FileRow.current_path,
                FileRow.status,
                FileRow.size,
                FileRow.fs_modified_at,
            ).where(FileRow.public_id.in_([e.file for e in some]))
        )
        known = {row.public_id: row for row in rows}
        for e in some:
            row = known.get(e.file)
            if row is None or not (allowed(row.current_path) and allowed(e.place)):
                gone.append(e.file)
            elif row.status is FileStatus.PRESENT:
                if (row.size, row.fs_modified_at) != (e.size, e.modified):
                    gone.append(e.file)
                elif e.missing_since is not None:
                    missing[e.file] = None  # it is back
            elif e.missing_since is None:
                missing[e.file] = now_ms
            elif now_ms - e.missing_since >= KEEP_MISSING_MS:
                gone.append(e.file)
    if entries and len(gone) == len(entries):
        store.clear()
    else:
        store.drop(gone)
        store.mark_missing(missing)
    if gone:
        log.info("text removed", extra={"files": len(gone)})
    return len(gone)
