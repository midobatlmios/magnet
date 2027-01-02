"""M7.8: turning the text in files on and off, seeing it and deleting it, on the web page."""

from __future__ import annotations

import html
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from magnet.database.models import FileRow
from magnet.engine.texts import TextStats
from magnet.text.permission import TextFolder, files_left_out, folders, leave_out, turn_on
from magnet.text.store import FileText, TextStore
from tests.demo import Demo
from tests.unit.test_settings_page import change, section
from tests.web import NOW, Browser

WORD = "zyxomatique"
EVIL = '<script>alert(1)</script></pre><img src=x onerror="alert(2)">{{ 7*7 }}'


@pytest.fixture
def docs(tmp_path: Path) -> Path:
    folder = tmp_path / "docs"
    (folder / "private").mkdir(parents=True)
    return folder


@pytest.fixture
def store(web: Browser) -> TextStore:
    web.controls.texts = TextStore(web.services.settings.data_dir)
    return web.controls.texts


def add(d: Demo, store: TextStore, folder: Path, name: str, body: str = WORD, **kw: object) -> str:
    """A file with this text in it. Returns its public ID."""
    d.s.commit()
    row = d.s.get_one(FileRow, d.file(name, folder=str(folder)))
    row.fs_modified_at = NOW
    d.s.commit()
    path = row.current_path
    store.put(FileText(row.id, row.public_id, path, 1, NOW, body, **kw), NOW)  # type: ignore[arg-type]
    return row.public_id


def fresh(s: Session) -> Session:
    """Sees what the page has written since."""
    s.commit()
    return s


def left(store: TextStore) -> list[str]:
    return [e.file for e in store.entries()]


def press(web: Browser, file: str, read: str) -> str:
    answer = web.post(f"/files/{file}/text", {"read": read})
    assert answer.status_code == 303 and answer.headers["location"] == f"/files/{file}"
    found = re.search(r'<p class="notice (\w+)">(.*?)</p>', web.get(f"/files/{file}"))
    assert found is not None
    return f"{found.group(1)}: {html.unescape(found.group(2))}"


def turn_on_(web: Browser, folder: Path) -> None:
    web.controls.write(lambda s: turn_on(s, str(folder)))


# ------------------------------------------------------------------ the settings page


def test_everything_is_off_and_the_risk_is_said(web: Browser) -> None:
    said = section(web, "text")
    assert "No folder is on: Magnet reads no text." in said
    assert "can show a password or bank details, and Magnet cannot tell" in said  # P12
    assert "not encrypted" in said and "never leaves this PC" in said
    assert "Delete all text" not in said and "Leave this folder out" not in said


def test_on_left_out_and_off(
    web: Browser, s: Session, d: Demo, store: TextStore, docs: Path
) -> None:
    said = change(web, "text", folder=str(docs), do="on")
    assert said.startswith(f"done: Magnet reads the text in {docs}.")
    assert "Magnet knows no files here" in section(web, "text")
    a = add(d, store, docs, "a.pdf")
    add(d, store, docs / "private", "b.pdf")
    add(d, store, docs, "empty.pdf", "")
    add(d, store, docs, "locked.pdf", "", why="encrypted")
    assert f"{docs} 2 files with text" in section(web, "text")
    assert re.search(r"2 files have text, [\d.]+ KB on the disk", section(web, "text"))

    private = str(docs / "private")
    said = change(web, "text", folder=private, do="out")
    assert said == f"done: {private} is left out. What Magnet had read there is deleted."
    assert a in left(store) and len(left(store)) == 3  # gone at once (P6)
    assert f"{private} left out Read it again" in section(web, "text")
    change(web, "text", on=private)
    assert folders(fresh(s)) == [TextFolder(str(docs), True)]

    said = change(web, "text", off=str(docs))
    assert "What it had read there is deleted" in said
    assert folders(fresh(s)) == [] and not store.path.exists()


def test_a_mistake_changes_nothing(web: Browser, s: Session, docs: Path, tmp_path: Path) -> None:
    (tmp_path / "other").mkdir()
    turn_on_(web, docs)
    for data, why in (
        ({"folder": str(docs / "privat"), "do": "out"}, "No such folder"),
        ({"folder": str(docs / "privat"), "do": "on"}, "No such folder"),
        ({"folder": str(tmp_path / "other"), "do": "out"}, "Magnet reads no text in"),
        ({"folder": "", "do": "on"}, "Which folder?"),
        ({"folder": str(Path.home()), "do": "on"}, f"{Path.home()} holds more than your documents"),
        ({"off": r"C:\other"}, "Magnet reads no text in"),
        ({}, "Which folder?"),
    ):
        assert f"problem: {why}" in change(web, "text", **data)
        assert folders(fresh(s)) == [TextFolder(str(docs), True)]


def test_delete_all_text(web: Browser, s: Session, d: Demo, store: TextStore, docs: Path) -> None:
    turn_on_(web, docs)
    add(d, store, docs, "a.pdf")
    assert "Delete all text" in section(web, "text")
    assert change(web, "text", delete="all").startswith("done: All text is deleted")
    assert folders(fresh(s)) == [] and not store.path.exists()
    assert "No folder is on" in section(web, "text")


def test_how_far_it_is(web: Browser, docs: Path) -> None:
    web.controls.stats = TextStats(waiting=1200, not_working=True)
    assert "1,200" not in section(web, "text")  # nothing is on
    turn_on_(web, docs)
    said = section(web, "text")
    assert "1,200 files wait to be read" in said and "See magnet status" in said


def test_damaged_text_does_not_break_the_pages(
    web: Browser, d: Demo, store: TextStore, docs: Path
) -> None:
    turn_on_(web, docs)
    file = add(d, store, docs, "a.pdf")
    store.path.write_bytes(b"no database" * 100)
    assert "cannot be counted" in section(web, "text")
    assert "cannot be shown just now" in web.get(f"/files/{file}")


def test_deleting_the_history_says_that_the_text_goes(web: Browser) -> None:
    assert "also delete all text read inside files" in section(web, "delete")


# ------------------------------------------------------------------ the page of a file


class Tags(HTMLParser):
    def __init__(self, page: str) -> None:
        super().__init__()
        self.found: list[tuple[str, dict[str, str | None]]] = []
        self.feed(page)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.found.append((tag, dict(attrs)))


def test_html_in_a_text_does_nothing(web: Browser, d: Demo, store: TextStore, docs: Path) -> None:
    turn_on_(web, docs)
    plain, evil = add(d, store, docs, "a.pdf"), add(d, store, docs, "b.pdf", EVIL)
    page = web.get(f"/files/{evil}")
    assert html.escape(EVIL, quote=False).split('"')[0] in page
    tags = [t for t, _ in Tags(page).found]
    assert tags == [t for t, _ in Tags(web.get(f"/files/{plain}")).found]
    assert not any(k.startswith("on") for _, a in Tags(page).found for k in a)


def test_never_read_this_file(
    web: Browser, s: Session, d: Demo, store: TextStore, docs: Path
) -> None:
    turn_on_(web, docs)
    file, other = add(d, store, docs, "a.pdf"), add(d, store, docs, "b.pdf")
    assert WORD in web.get(f"/files/{file}")
    assert press(web, file, "never").startswith("done: Magnet never reads this file.")
    assert left(store) == [other] and files_left_out(fresh(s)) == {file}
    page = web.get(f"/files/{file}")
    assert WORD not in page and "must not read this file" in page
    assert "1 single file is never read" in section(web, "text")
    assert press(web, file, "yes").startswith("done: Magnet may read this file again")
    assert files_left_out(fresh(s)) == frozenset()
    assert "has not read this file yet" in web.get(f"/files/{file}")
    assert press(web, file, "maybe").startswith("problem:")


@pytest.mark.parametrize(
    ("body", "more", "said"),
    [
        ("", {}, "found no text in it"),
        ("", {"why": "encrypted"}, "could not read it: it needs a password."),
        ("", {"why": "not_now"}, "could not read it: it did not work"),
        ("x", {"cut": True}, "There is more in the file"),
        ("x", {"pages": (3, 4)}, "Some pages are still to be read"),
    ],
)
def test_what_became_of_a_file(
    web: Browser,
    d: Demo,
    store: TextStore,
    docs: Path,
    body: str,
    more: dict[str, object],
    said: str,
) -> None:
    turn_on_(web, docs)
    assert said in web.get(f"/files/{add(d, store, docs, 'a.pdf', body, **more)}")


def test_nothing_about_text_where_it_is_not_read(
    web: Browser, s: Session, d: Demo, store: TextStore, docs: Path
) -> None:
    off = add(d, store, docs, "a.pdf")
    assert WORD not in web.get(f"/files/{off}") and "Text in this file" not in web.get(
        f"/files/{off}"
    )
    turn_on_(web, docs)
    fresh(s).query(FileRow).one().size = 2  # changed since
    s.commit()
    page = web.get(f"/files/{off}")
    assert WORD not in page and "has not read this file yet" in page


def test_unknown_files_cannot_be_left_out(web: Browser, s: Session) -> None:
    answer = web.press("/files/nobody/text", {"read": "never"}, 409)
    assert answer["text"] == "No such file"
    assert files_left_out(fresh(s)) == frozenset()


def test_all_works_with_the_keyboard_and_without_script(
    web: Browser, d: Demo, store: TextStore, docs: Path
) -> None:
    """Only what a browser can reach with Tab and press with Enter or Space."""
    turn_on_(web, docs)
    file = add(d, store, docs, "a.pdf")
    page = web.get("/settings")
    part = page[page.index('<h2 id="text"') : page.index('<h2 id="titles"')]
    for tag, attributes in Tags(part + web.get(f"/files/{file}")).found:
        assert "onclick" not in attributes and attributes.get("tabindex") in (None, "0", "-1")
        if tag == "form":
            assert attributes["method"] == "post" or attributes["action"] == "/search"
    buttons = [a for t, a in Tags(part).found if t == "button"]
    assert len(buttons) == 4 and all(a.get("name") and a.get("value") for a in buttons)
    assert all(a.get("aria-label") for t, a in Tags(part).found if t == "input" and "list" in a)
    shown = [a for t, a in Tags(web.get(f"/files/{file}")).found if t == "pre"]
    assert shown[0]["tabindex"] == "0" and shown[0]["aria-label"]  # can be scrolled with the keys


def test_a_file_left_out_twice(s: Session) -> None:
    leave_out(s, "a", True)
    leave_out(s, "a", True)
    leave_out(s, "b", True)
    leave_out(s, "c", False)
    assert files_left_out(fresh(s)) == {"a", "b"}
