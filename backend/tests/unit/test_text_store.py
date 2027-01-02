"""M7.3: the file with the text, and that deleted text is really gone (P5 to P7)."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any
from zlib import crc32

import pytest
from sqlalchemy import delete
from sqlalchemy.orm import Session

from magnet.core.errors import DatabaseError
from magnet.database.models import FileRow, FileStatus
from magnet.text import finding
from magnet.text import store as module
from magnet.text.documents import MAX_CHARS
from magnet.text.store import KEEP_MISSING_MS, FileText, TextStore, sweep

NOW = 1_800_000_000_000
# Not in any other word, so that the index cannot shorten it.
WORD = "zyxomatique"


@pytest.fixture
def store(tmp_path: Path) -> TextStore:
    return TextStore(tmp_path / "data")


def text(file: str = "a", body: str = WORD, **kw: Any) -> FileText:
    given = {"place": rf"C:\docs\{file}.pdf", "size": 10, "modified": 20, **kw}
    return FileText(**{"row": crc32(file.encode()), "file": file, "body": body, **given})


def find(store: TextStore, *words: str) -> list[str]:
    """The files with all the words in their text."""
    hits = finding.find(store.path, words) or ["[]"]
    rows = set.intersection(*(set(json.loads(h)) for h in hits))
    return [e.file for e in store.entries() if e.row in rows]


def holds(store: TextStore, word: str = WORD) -> bool:
    """Is the word in any file of the folder, as plain bytes?"""
    files = [p for p in store.path.parent.rglob("*") if p.is_file()]
    return any(word.encode() in p.read_bytes() for p in files)


def test_there_is_no_file_until_there_is_text(store: TextStore) -> None:
    assert store.entries() == [] and find(store, "a") == [] and store.body("a") is None
    assert store.drop(["a"]) == 0
    store.clear()
    assert not store.path.parent.exists()
    store.put(text(), NOW)
    assert [p.name for p in store.path.parent.iterdir()] == ["text.db"]  # and nothing beside it


def test_words_are_found(store: TextStore) -> None:
    store.put(text("fr", "Le reçu de l'équipe :\n26DV4507, payé à Témara"), NOW)
    store.put(text("en", "The invoice for the team"), NOW + 1)
    store.put(text("both", "reçu and invoice"), NOW + 2)
    found = {
        ("recu",): ["both", "fr"], ("REÇU", "equipe"): ["fr"], ("26dv",): ["fr"],
        ("inv",): ["both", "en"], ("voice",): [], ("invoice", "paye"): [], ("4507",): [],
        ("l'équipe",): ["fr"], ("-",): [], ('"',): [], ("OR",): [], ("an",): [],
        ("and",): ["both"], ("the team",): ["en"], ("team the",): [], ("in*",): [],
    }  # fmt: skip
    for words, files in found.items():
        assert sorted(find(store, *words)) == files, words


def test_a_new_text_replaces_the_old_one(store: TextStore) -> None:
    store.put(text(), NOW)
    assert holds(store)
    store.put(text(body="something else", size=11), NOW + 1)
    assert find(store, WORD) == [] and store.body("a") == "something else"
    assert [e.size for e in store.entries()] == [11]
    assert not holds(store)


def test_long_and_odd_text(store: TextStore) -> None:
    store.put(text("long", "word " * MAX_CHARS + WORD), NOW)
    body = store.body("long")
    assert body is not None and len(body) <= MAX_CHARS and WORD not in body
    store.put(text("odd", "a\x00b\ud800c\r\nd\te"), NOW)
    assert store.body("odd") == "a b c \nd\te"
    store.put(text("empty", ""), NOW)  # read, and there was nothing: not read again
    assert store.body("empty") == "" and len(store.entries()) == 3


def test_one_deleted_text_leaves_no_trace(store: TextStore) -> None:
    for n in range(40):
        store.put(text(f"f{n}", f"{WORD}{n}x " + "filling words " * 300), NOW)
    assert all(holds(store, f"{n}x") for n in (0, 39))
    assert store.drop(["f0", "f39", "unknown"]) == 2
    for n in (0, 39):
        assert not holds(store, f"{WORD}{n}x") and find(store, f"{WORD}{n}x") == []
    with closing(sqlite3.connect(store.path)) as db:  # the index shortens words: ask it, too
        db.execute("CREATE VIRTUAL TABLE temp.v USING fts5vocab('main', 'words', 'row')")
        terms = {t for (t,) in db.execute("SELECT term FROM temp.v")}
    assert f"{WORD}1x" in terms and not {f"{WORD}0x", f"{WORD}39x"} & terms


def test_many_deleted_texts_leave_no_trace(store: TextStore) -> None:
    for n in range(60):
        store.put(text(f"f{n}", f"{WORD}{n}x " + "filling words " * 100), NOW)
    assert store.drop(f"f{n}" for n in range(0, 60, 2)) == 30
    assert not any(holds(store, f"{WORD}{n}x") for n in range(0, 60, 2))
    with closing(sqlite3.connect(store.path)) as db:
        db.execute("CREATE VIRTUAL TABLE temp.v USING fts5vocab('main', 'words', 'row')")
        terms = {t for (t,) in db.execute("SELECT term FROM temp.v")}
        secure = db.execute("SELECT v FROM words_config WHERE k = 'secure-delete'").fetchone()
    assert terms == {f"{WORD}{n}x" for n in range(1, 60, 2)} | {"filling", "words"}
    assert secure == (1,)  # on again for the next single one
    assert len(find(store, WORD)) == 30
    store.drop(["f1"])  # word by word again
    assert not holds(store, f"{WORD}1x") and len(find(store, WORD)) == 29


def test_all_deleted(store: TextStore) -> None:
    store.put(text(), NOW)
    journal = store.path.with_name("text.db-journal")
    journal.write_bytes(WORD.encode())  # from a crash
    store.clear()
    assert list(store.path.parent.iterdir()) == []


def test_the_bytes_are_overwritten_even_if_the_file_cannot_go(
    store: TextStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.put(text(), NOW)

    def refuse(self: Path, missing_ok: bool = False) -> None:
        raise PermissionError("in use")

    monkeypatch.setattr(Path, "unlink", refuse)
    with pytest.raises(DatabaseError, match="could not be deleted"):
        store.clear()
    monkeypatch.undo()
    assert store.path.stat().st_size == 0
    store.put(text("b", "new"), NOW)  # an empty file is a fresh start
    assert find(store, "new") == ["b"]


@pytest.mark.parametrize("damage", ["text", "middle", "version"])
def test_a_damaged_file_is_made_again(store: TextStore, damage: str) -> None:
    for n in range(20):
        store.put(text(f"f{n}", f"{WORD} " + "filling words " * 300), NOW)
    if damage == "text":
        store.path.write_bytes(b"this is no database" * 100)
    elif damage == "middle":
        data = bytearray(store.path.read_bytes())
        data[4096:] = b"\xff" * (len(data) - 4096)
        store.path.write_bytes(data)
    else:
        with closing(sqlite3.connect(store.path)) as db:
            db.execute("PRAGMA user_version=99")
    with pytest.raises(finding.TextBusy):  # a search repairs nothing, and says so
        finding.find(store.path, [WORD])
    assert store.entries() == [] and not holds(store)
    assert store.thrown_away == (damage != "version")
    store.put(text(), NOW)
    assert find(store, WORD) == ["a"]


def test_an_error_is_no_damage_and_says_no_word(
    store: TextStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.put(text(), NOW)
    monkeypatch.setattr(module, "BUSY_TIMEOUT_S", 0.05)
    with closing(sqlite3.connect(store.path, isolation_level=None)) as other:
        other.execute("BEGIN EXCLUSIVE")
        with pytest.raises(DatabaseError) as found:
            store.body("a")
    assert WORD not in str(found.value) and found.value.__cause__ is None
    assert find(store, WORD) == ["a"] and store.thrown_away == 0


def test_a_cut_off_write_is_undone(store: TextStore, monkeypatch: pytest.MonkeyPatch) -> None:
    store.put(text(), NOW)

    def fail(body: str) -> str:
        raise RuntimeError

    monkeypatch.setattr(module, "_clean", fail)
    with pytest.raises(RuntimeError):
        store.put(text(body="new"), NOW)
    with pytest.raises(ZeroDivisionError):
        store._do(lambda db: db.execute("DELETE FROM texts") and 1 / 0, None)
    assert find(store, WORD) == ["a"]


# ------------------------------------------------------------------ the sweep


@pytest.fixture
def add(s: Session, store: TextStore) -> Callable[..., FileRow]:
    """A file that Magnet knows, with its text."""

    def work(name: str, **kw: object) -> FileRow:
        path = rf"C:\docs\{name}.pdf"
        row = FileRow(
            public_id=name, original_name=f"{name}.pdf", current_path=path,
            path_key=path.casefold(), size=10, fs_modified_at=20,
            first_seen_at=NOW, last_seen_at=NOW,
        )  # fmt: skip
        s.add(row)
        s.flush()
        store.put(text(name, f"{WORD}{name}", row=row.id, **kw), NOW)
        return row

    return work


def left(store: TextStore) -> list[str]:
    return [e.file for e in store.entries()]


def everything(path: str) -> bool:
    return True


def test_what_is_right_stays(s: Session, store: TextStore, add: Callable[..., FileRow]) -> None:
    add("a")
    add("b")
    assert sweep(s, store, everything, NOW) == 0 and left(store) == ["a", "b"]


def test_changed_moved_out_or_forgotten(
    s: Session, store: TextStore, add: Callable[..., FileRow]
) -> None:
    rows = {n: add(n) for n in ("stays", "size", "time", "moved", "moved_inside", "unknown")}
    add("linked", place=r"D:\private\x.pdf")
    rows["size"].size = 11
    rows["time"].fs_modified_at = 21
    rows["moved"].current_path = r"C:\other\moved.pdf"
    rows["moved_inside"].current_path = r"C:\docs\deep\moved.pdf"
    s.execute(delete(FileRow).where(FileRow.public_id == "unknown"))
    s.flush()
    assert sweep(s, store, lambda p: p.startswith("C:\\docs\\"), NOW) == 5
    assert left(store) == ["stays", "moved_inside"]
    for name in ("size", "time", "moved", "unknown", "linked"):
        assert not holds(store, f"{WORD}{name}") or name == "moved"  # part of "moved_inside"
    assert find(store, f"{WORD}moved") == ["moved_inside"]


@pytest.mark.parametrize("status", [FileStatus.MISSING, FileStatus.MOVED_PROBABLE])
def test_a_missing_file_keeps_its_text_for_thirty_days(
    s: Session, store: TextStore, add: Callable[..., FileRow], status: FileStatus
) -> None:
    row = add("a")
    add("b")
    row.status = status
    day = 86_400_000
    assert sweep(s, store, everything, NOW) == 0
    assert sweep(s, store, everything, NOW + 29 * day) == 0
    row.status = FileStatus.PRESENT  # back: the days start again
    assert sweep(s, store, everything, NOW + 31 * day) == 0
    row.status = status
    assert sweep(s, store, everything, NOW + 32 * day) == 0
    assert sweep(s, store, everything, NOW + 32 * day + KEEP_MISSING_MS - 1) == 0
    assert sweep(s, store, everything, NOW + 32 * day + KEEP_MISSING_MS) == 1
    assert left(store) == ["b"]


def test_only_the_files_just_recorded(
    s: Session, store: TextStore, add: Callable[..., FileRow]
) -> None:
    rows = [add(n) for n in ("a", "b", "c")]
    for row in rows:
        row.size = 11
    s.flush()
    assert sweep(s, store, everything, NOW, only=[]) == 0
    assert sweep(s, store, everything, NOW, only=[rows[1].id, 999]) == 1
    assert left(store) == ["a", "c"] and not holds(store, f"{WORD}b")


def test_nothing_allowed_means_no_file(
    s: Session, store: TextStore, add: Callable[..., FileRow]
) -> None:
    add("a")
    assert sweep(s, store, lambda _: False, NOW) == 1
    assert not store.path.exists()


# ------------------------------------------------------------------ for the job (M7.6)


def test_what_was_tried_is_remembered(store: TextStore) -> None:
    store.put(text("bad", "", why="damaged", tries=1), NOW)
    store.put(text("scan", "page 1", cut=True, again_at=NOW, pages=(1, 2)), NOW)
    bad, scan = store.entries()
    assert (bad.why, bad.tries, bad.again_at, bad.pages) == ("damaged", 1, None, ())
    assert (scan.why, scan.cut, scan.again_at, scan.pages) == (None, True, NOW, (1, 2))
    # No room for more pages: then it is not asked for them again.
    store.put(text("scan", "word " * MAX_CHARS, again_at=NOW, pages=(2,)), NOW)
    scan = store.entries()[-1]
    assert (scan.cut, scan.again_at, scan.pages) == (True, None, ())


def test_a_text_is_only_kept_if_it_is_still_allowed(store: TextStore) -> None:
    assert not store.put(text(), NOW, only_if=lambda: False)
    assert not store.path.exists()
    assert store.put(text(), NOW, only_if=lambda: True)
