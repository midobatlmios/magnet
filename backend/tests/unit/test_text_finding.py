"""M7.7: a search looks into the text, and shows a short piece around the words."""

from __future__ import annotations

import io
import logging
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from magnet.cli import main
from magnet.core.clock import ms_to_datetime
from magnet.core.config import load_settings
from magnet.database.models import FileRow, FileStatus
from magnet.search.query import SearchResult, search
from magnet.text import finding
from magnet.text.finding import AFTER, BEFORE, piece
from magnet.text.store import FILE_NAME, FileText, TextStore
from tests.demo import DAY, HOUR, Demo
from tests.web import NOW, Browser

WORD = "zyxomatique"


@pytest.fixture
def store(migrated_db: Path) -> TextStore:
    return TextStore(migrated_db.parent)


def file(d: Demo, store: TextStore, name: str, body: str, ago: int = 0, **facts: object) -> int:
    """A file that has this text in it."""
    file_id = d.file(name, ago, **facts)  # type: ignore[arg-type]
    row = d.s.get_one(FileRow, file_id)
    row.fs_modified_at = NOW - ago
    d.s.flush()
    store.put(text_of(row, body), NOW)
    return file_id


def text_of(row: FileRow, body: str) -> FileText:
    assert row.size is not None and row.fs_modified_at is not None
    return FileText(row.id, row.public_id, row.current_path, row.size, row.fs_modified_at, body)


def look(s: Session, store: TextStore, query: str, **kw: object) -> SearchResult:
    today = ms_to_datetime(NOW).astimezone().date()
    return search(s, query, today, text_db=store.path, **kw)  # type: ignore[arg-type]


def ids(result: SearchResult) -> list[int]:
    return [f.id for f in result.files]


def shown(body: str, *words: str) -> str:
    """The piece, with the found words in brackets."""
    return "".join(f"[{p.text}]" if p.found else p.text for p in piece(body, words))


# ------------------------------------------------------------------ which files


def test_names_come_before_text(s: Session, d: Demo, store: TextStore) -> None:
    newest = file(d, store, "scan.pdf", "the invoice of May", HOUR)
    old = d.file("invoice old.pdf", 5 * DAY)
    both = file(d, store, "invoice new.pdf", "the invoice of June", 2 * DAY)
    older = file(d, store, "photo.png", "INVOICES", 3 * DAY)
    result = look(s, store, "invoice")
    assert ids(result) == [both, old, newest, older]
    assert (result.total, result.by_text, result.with_text) == (4, 2, True)
    in_text = {f.public_id for f in result.files if f.id in (newest, older)}
    assert result.pieces.keys() == in_text  # a name that fits needs no piece
    first = look(s, store, "invoice", limit=3)
    assert (ids(first), first.total, len(first.pieces)) == ([both, old, newest], 4, 1)


def test_each_word_is_in_the_text_or_in_the_names(s: Session, d: Demo, store: TextStore) -> None:
    a = file(d, store, "atlas.pdf", "a contract for the harbor")
    file(d, store, "other.pdf", "a contract")
    assert ids(look(s, store, "atlas contract")) == [a]
    assert ids(look(s, store, "contract harbor")) == [a]
    assert ids(look(s, store, "atlas contract zeppelin")) == []
    assert ids(look(s, store, '"contract for" atlas')) == [a]
    assert ids(look(s, store, '"harbor contract"')) == []


def test_filters_count_for_text_too(s: Session, d: Demo, store: TextStore) -> None:
    pdf = file(d, store, "a.pdf", WORD)
    image = file(d, store, "b.png", WORD, 40 * DAY, kind="image")
    s.get_one(FileRow, image).status = FileStatus.MISSING
    s.flush()
    assert ids(look(s, store, WORD)) == [pdf, image]
    assert ids(look(s, store, f"pdfs {WORD}")) == [pdf]
    assert ids(look(s, store, f"{WORD} today")) == [pdf]
    assert ids(look(s, store, WORD, statuses=[FileStatus.MISSING])) == [image]


def test_text_of_a_file_that_changed_is_not_shown(s: Session, d: Demo, store: TextStore) -> None:
    names = ("same", "size", "time", "other")
    same, size, time, other = (
        file(d, store, f"{n}.pdf", WORD, i * HOUR) for i, n in enumerate(names, 1)
    )
    s.get_one(FileRow, size).size = 2
    s.get_one(FileRow, time).fs_modified_at = 5
    s.get_one(FileRow, other).public_id = "used again"  # the row number, by another file
    s.flush()
    result = look(s, store, WORD)
    assert (ids(result), result.total, result.by_text) == ([same], 1, 1)


def test_the_page_is_full_with_old_texts(s: Session, d: Demo, store: TextStore) -> None:
    files = [file(d, store, f"{i}.pdf", WORD, i * HOUR) for i in range(8)]
    for i in (0, 2, 6):
        s.get_one(FileRow, files[i]).size = 2
    s.flush()
    result = look(s, store, WORD, limit=3)
    assert ids(result) == [files[1], files[3], files[4]]
    assert result.total == 6  # one more than there are: 6 is old too, but not on this page


def test_many_old_texts(
    s: Session, d: Demo, store: TextStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = [file(d, store, f"{i}.pdf", WORD, i * HOUR) for i in range(12)]
    for i in (0, 3, 4, 8, 10):
        s.get_one(FileRow, files[i]).size = 2
    s.flush()
    asked: list[int] = []
    real = finding.facts

    def counted(path: Path) -> dict[int, finding.FileFacts]:
        asked.append(1)
        return real(path)

    monkeypatch.setattr(finding, "facts", counted)
    result = look(s, store, WORD, limit=2)  # 0 is old
    assert (ids(result), result.total, result.by_text) == ([files[1], files[2]], 11, 11)
    assert not asked  # 1 and 2 are right: nobody looked further
    result = look(s, store, WORD, limit=3)  # 0 is old, then 3: now all are compared
    assert (ids(result), result.total, result.by_text) == ([files[i] for i in (1, 2, 5)], 7, 7)
    assert asked == [1]
    result = look(s, store, WORD, limit=50)  # all on one page: counted exactly
    assert result.total == len(result.files) == 7 and asked == [1]


@pytest.mark.parametrize("words", ["", "report", "re", "pdfs report", "report zeppelin", "today"])
def test_without_text_everything_is_as_before(
    s: Session, d: Demo, store: TextStore, words: str
) -> None:
    for i, name in enumerate(("report.pdf", "Annual Report.pdf", "red.png", "x.txt")):
        d.file(name, i * DAY)
    before = search(s, words, ms_to_datetime(NOW).astimezone().date())
    assert look(s, store, words) == before and not before.with_text
    assert not store.path.exists()  # a search does not make it


# ------------------------------------------------------------------ text that cannot be read


@pytest.mark.parametrize("damage", ["no database", "version", "middle"])
def test_damaged_text_is_left_alone(s: Session, d: Demo, store: TextStore, damage: str) -> None:
    named = d.file(f"{WORD}.pdf")
    file(d, store, "a.pdf", f"{WORD} " + "filling " * 3000)
    if damage == "no database":
        store.path.write_bytes(b"this is no database" * 100)
    elif damage == "version":
        with closing(sqlite3.connect(store.path)) as db:
            db.execute("PRAGMA user_version=99")
    else:
        data = store.path.read_bytes()
        store.path.write_bytes(data[:4096] + b"\xff" * (len(data) - 4096))
    before = store.path.read_bytes()
    result = look(s, store, WORD)
    assert (ids(result), result.total, result.text_busy) == ([named], 1, True)
    assert store.path.read_bytes() == before


def test_while_the_engine_writes(
    s: Session,
    d: Demo,
    store: TextStore,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    named = d.file(f"{WORD}.pdf")
    file(d, store, "a.pdf", WORD)
    monkeypatch.setattr(finding, "WAIT_S", 0.05)
    with closing(sqlite3.connect(store.path, isolation_level=None)) as other:
        other.execute("BEGIN EXCLUSIVE")
        with caplog.at_level(logging.DEBUG):
            result = look(s, store, WORD)
    assert (ids(result), result.text_busy) == ([named], True)
    assert "cannot be searched now" in caplog.text and WORD not in caplog.text
    assert look(s, store, WORD).total == 2


@pytest.mark.parametrize("step", ["pieces", "facts"])
def test_text_that_goes_during_the_search(
    s: Session, d: Demo, store: TextStore, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    named = d.file(f"{WORD}.pdf")
    for i in range(4):
        s.get_one(FileRow, file(d, store, f"{i}.pdf", WORD)).size = 2
    s.flush()

    def gone(*args: object) -> None:
        raise finding.TextBusy

    monkeypatch.setattr(finding, step, gone)
    result = look(s, store, WORD, limit=2)
    assert (ids(result), result.total, result.by_text) == ([named], 1, 0)
    assert result.text_busy and not result.pieces


def test_an_error_does_not_keep_the_file_locked(
    s: Session, d: Demo, store: TextStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("a.pdf", "b.pdf"):
        file(d, store, name, WORD)

    def fail(*args: object) -> None:
        raise RuntimeError

    monkeypatch.setattr(finding, "piece", fail)
    with pytest.raises(RuntimeError) as kept:  # as long as somebody holds on to the error
        look(s, store, WORD)
    with closing(sqlite3.connect(store.path, isolation_level=None, timeout=0.05)) as other:
        other.execute("BEGIN EXCLUSIVE")
    assert kept.value.__traceback__ is not None


# ------------------------------------------------------------------ the short piece


def test_the_words_are_marked() -> None:
    assert shown("Pay the invoice now", "invoice") == "Pay the [invoice] now"
    assert shown("Invoices, INVOICE", "invoice") == "[Invoices], [INVOICE]"
    assert shown("Reçu de l'ÉQUIPE", "recu", "équipe") == "[Reçu] de l'[ÉQUIPE]"
    assert shown("Rec\u0327u pay\u00e9", "paye") == "Rec\u0327u [pay\u00e9]"
    assert shown("annual\n\n  report 2026", '"annual report"') == "[annual report] 2026"
    assert shown("le reste, re: le", "re") == "le reste, [re]: le"  # short: only the word itself
    assert shown("invoice reinvoice", "invoice") == "[invoice] reinvoice"
    assert shown("فاتورة رقم 12", "فاتورة") == "[فاتورة] رقم 12"
    assert shown("nothing here", "invoice") == "" and shown("a (b", "(", "*") == ""


def test_the_piece_is_short_and_made_of_whole_words() -> None:
    body = "before " * 50 + "invoice " + "after " * 50
    said = shown(body, "invoice")
    assert said.startswith("… before before") and said.endswith("after …")
    assert "[invoice]" in said and len(said) < BEFORE + AFTER + 20
    assert set(said.replace("…", "").split()) == {"before", "[invoice]", "after"}
    endless = shown("x" * 5000 + " invoice " + "y" * 5000, "invoice")
    assert "[invoice]" in endless and len(endless) < BEFORE + AFTER + 20


def test_two_places_at_most() -> None:
    gap = " gap" * 100
    body = f"first{gap} second{gap} third"
    said = shown(body, "third", "first", "second")
    assert "[first]" in said and "[third]" in said and "[second]" not in said
    assert said.count("…") == 1
    near = shown(f"{gap} first and second {gap}", "first", "second")
    assert "[first] and [second]" in near and near.count("…") == 2


def test_overlapping_places_are_shown_once() -> None:
    body = "one " + "mid " * 20 + "two " + "end " * 60
    said = shown(body, "two", "one")
    assert said.count("[one]") == said.count("[two]") == 1 and said.count("mid") == 20


# ------------------------------------------------------------------ command and page


def command(*words: str) -> str:
    out, err = io.StringIO(), io.StringIO()
    assert main(["search", *words], out=out, err=err) == 0 and err.getvalue() == ""
    return out.getvalue()


@pytest.fixture
def same_folder(migrated_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``magnet search`` looks into the database of ``s``."""
    settings = load_settings(data_dir=migrated_db.parent)
    monkeypatch.setattr("magnet.cli.load_settings", lambda *a, **kw: settings)


@pytest.mark.usefixtures("same_folder")
def test_the_command(s: Session, d: Demo, store: TextStore) -> None:
    d.file("invoice.pdf", DAY)
    s.commit()
    assert "text in the name, window title or website\n" in command("invoice")
    file(d, store, "scan.pdf", "Pay\nthe \x1b[31m invoice now")
    s.commit()
    said = command("invoice")
    assert "text in the name, window title, website or file\n" in said
    assert "2 files, newest first; 1 found by the text inside, shown last:" in said
    assert "1 file, newest first, found by the text inside:" in command("now")
    assert said.index("invoice.pdf") < said.index("scan.pdf")
    assert "in it" in said and "invoice now" in said and "\x1b" not in said
    store.path.write_bytes(b"no database" * 100)
    said = command("invoice")
    assert "could not be searched just now" in said and "1 file, newest first:" in said


def test_the_page(web: Browser, s: Session, d: Demo, store: TextStore) -> None:
    d.file("invoice.pdf", DAY)
    file(d, store, "scan.pdf", "<script>alert(1)</script> the invoice & more")
    s.commit()
    page = web.get("/search", q="invoice")
    assert "2 files, newest first; 1 found by the text inside, shown last." in page
    assert "1 file, newest first, found by the text inside." in web.get("/search", q="more")
    assert page.count("Found in the text") == 1 and "<mark>invoice</mark>" in page
    assert "<script>alert" not in page and "&lt;script&gt;alert(1)" in page
    assert "&amp; more" in page
    store.path.write_bytes(b"no database" * 100)
    page = web.get("/search", q="invoice")
    assert "could not be searched just now" in page and "1 file, newest first." in page


def test_the_constant_is_the_file_of_the_store(store: TextStore) -> None:
    assert store.path.name == FILE_NAME
