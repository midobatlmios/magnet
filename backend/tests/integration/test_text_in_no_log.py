"""M7.9, P9: what is in the user's files, and what was searched, is in no log, no error, no
status and no file name. Looked for in everything Magnet writes, while as much as possible
goes wrong with the secret words in the message of each error.

Logging is at its most talkative, which even shows paths and titles; text must not be there.
"""

from __future__ import annotations

import io
import json
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.orm import Session

from magnet.api.routes import texts as text_pages
from magnet.cli import main
from magnet.core.config import Settings
from magnet.core.errors import DatabaseError
from magnet.core.logging import setup_logging
from magnet.engine.engine import MagnetEngine
from magnet.text import finding
from magnet.text.permission import turn_on
from magnet.text.reader import TextReader
from magnet.text.store import TextStore
from tests import documents as make
from tests.fakes import FakeWindowApi
from tests.integration.test_engine import (
    db,
    file_row,
    home,
    make_engine,
    settings,
    wait_for,
    windows,
)
from tests.integration.test_no_user_file_changed import LiveBrowser
from tests.integration.test_text_reading import read_at_once
from tests.pictures import picture, saved

__all__ = ["db", "home", "settings", "windows"]
pytestmark = pytest.mark.windows

WORD, NUMBER, SEARCHED = "zyxomatique", "88213", "quixotry"
SECRETS = (WORD, NUMBER, SEARCHED)
SAID = f"{WORD} {NUMBER} {SEARCHED}"  # in each error


def leaks(folder: Path) -> list[str]:
    """Every file below, its name and its bytes, but not the one place where text belongs."""
    found = []
    for path in sorted(p for p in folder.rglob("*") if p.is_file() and p.name != "text.db"):
        data = path.read_bytes().lower()
        for secret in SECRETS:
            forms = (secret.encode(), secret.encode("utf-16-le"))
            if secret in path.name.lower() or any(f in data for f in forms):
                found.append(f"{secret} in {path.name}")
    return found


@pytest.fixture
def talkative(settings: Settings) -> Iterator[Settings]:
    chosen = settings.model_copy(update={"log_level": "DEBUG", "debug_sensitive_logging": True})
    logger = setup_logging(chosen)
    yield chosen
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()
    logger.propagate = True


@pytest.fixture
def engine(
    talkative: Settings,
    home: dict[str, Path],
    windows: FakeWindowApi,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[MagnetEngine]:
    read_at_once(monkeypatch)
    monkeypatch.setenv("MAGNET_DATA_DIR", str(talkative.data_dir))
    engine = make_engine(talkative, home, windows).start()
    yield engine
    engine.stop()


def log_lines(settings: Settings) -> list[dict[str, Any]]:
    text = (settings.log_dir / "magnet.log").read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines()]


def traces(settings: Settings, name: str) -> int:
    return sum(name in line.get("exc", "") for line in log_lines(settings))


def test_the_secret_words_are_nowhere(
    engine: MagnetEngine,
    talkative: Settings,
    home: dict[str, Path],
    db: Callable[[], Session],
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    down = home["downloads"]
    texts, store = engine.parts.texts, engine.parts.text
    assert texts is not None and store is not None
    files = {
        "note.txt": SAID.encode(),
        "table.csv": f"a;{WORD}\n{NUMBER};b".encode("utf-16"),
        "letter.docx": make.docx(make.paragraph(SAID)),
        "invoice.pdf": make.pdf(f"{SAID} with enough letters on it"),
        "shot.png": saved(picture(lines=(f"Facture {NUMBER}",))),
        "broken.pdf": b"%PDF-1.4 " + SAID.encode(),
        "broken.docx": make.docx(f"<w:p><w:r><w:t>{SAID}</w:t>"),  # XML that stops too early
        "no picture.png": SAID.encode(),
    }
    for name, data in files.items():
        (down / name).write_bytes(data)
    assert wait_for(lambda: all(file_row(db, name) for name in files))

    # --- read all of them
    engine.write(lambda s: turn_on(s, str(down)))
    engine.text_changed()
    assert wait_for(lambda: texts.stats.read + texts.stats.unreadable == len(files), 90)
    assert texts.stats.unreadable >= 2 and WORD in (store.body(public_id(db, "note.txt")) or "")

    # --- use them: the pages and the command
    web = LiveBrowser(engine)
    web.client._transport.raise_server_exceptions = False  # type: ignore[attr-defined]
    try:
        use(web, public_id(db, "note.txt"))
        assert leaks(talkative.data_dir) == []

        # --- each step fails, and its error says the words
        def fail(*args: object, **kw: object) -> Any:
            raise RuntimeError(SAID)

        for owner, step, act in (
            (finding, "find", lambda: web.client.get(f"/search?q={SEARCHED}")),
            (finding, "pieces", lambda: web.client.get(f"/search?q={WORD}")),
            (finding, "piece", lambda: web.client.get(f"/search?q={WORD}")),
            (finding, "stored", lambda: web.client.get(f"/files/{public_id(db, 'note.txt')}")),
            (text_pages, "overview", lambda: web.client.get("/settings")),
        ):
            with monkeypatch.context() as broken:
                broken.setattr(owner, step, fail)
                seen = traces(talkative, "RuntimeError")
                answer = act()
                assert answer.status_code == 500, step
                assert WORD not in answer.text and NUMBER not in answer.text
                assert traces(talkative, "RuntimeError") > seen, step  # it was logged
        for place, step in ((TextReader, "read"), (TextStore, "put"), (TextStore, "entries")):
            with monkeypatch.context() as broken:
                broken.setattr(place, step, fail)
                seen = traces(talkative, "RuntimeError")
                (down / "note.txt").write_text(f"{SAID} {step}")
                assert wait_for(lambda seen=seen: traces(talkative, "RuntimeError") > seen), step  # type: ignore[misc]
        assert leaks(talkative.data_dir) == []

        # --- text.db is in use, then damaged
        monkeypatch.setattr("magnet.text.store.BUSY_TIMEOUT_S", 0.05)
        with closing(sqlite3.connect(store.path, isolation_level=None)) as other:
            other.execute("BEGIN EXCLUSIVE")
            web.client.get(f"/search?q={SEARCHED}+{WORD}")
            with pytest.raises(DatabaseError) as found:
                store.body(SEARCHED)
            other.execute("ROLLBACK")
        assert not any(secret in str(found.value) for secret in SECRETS)
        store.path.write_bytes(SAID.encode() * 500)
        web.client.get(f"/search?q={SEARCHED}")
        engine.text_changed()  # or nobody may look into it for ten minutes
        assert wait_for(lambda: any("damaged" in x["msg"] for x in log_lines(talkative)))

        # --- a process that says the words and then breaks
        process = texts._reader.documents
        code = f"import sys; print({SAID!r}, flush=True); sys.exit({SAID!r})"
        monkeypatch.setattr(process, "command", [process.command[0], "-c", code])
        process.close()
        (down / "last.txt").write_text(SAID)
        assert wait_for(lambda: any("does not start" in x["msg"] for x in log_lines(talkative)))
    finally:
        web.close()

    engine._write_status()
    engine._log_footprint()
    out = io.StringIO()
    main(["status"], out=out, err=out)
    assert "text in files" in out.getvalue()
    engine.stop()
    printed = "".join(capfd.readouterr()) + out.getvalue()
    assert not any(secret in printed.lower() for secret in SECRETS)
    assert leaks(talkative.data_dir) == []
    assert len(log_lines(talkative)) > 20


def public_id(db: Callable[[], Session], name: str) -> str:
    row = file_row(db, name)
    assert row is not None
    return row.public_id


def use(web: LiveBrowser, file: str) -> None:
    """The words are shown where they belong: on the page, and by the command."""
    for page in (f"/search?q={WORD}", f"/files/{file}"):
        assert WORD in web.client.get(page).text
    web.client.get(f"/search?q={SEARCHED}+project:{NUMBER}")
    web.client.get("/settings")
    out = io.StringIO()
    assert main(["search", WORD], out=out, err=out) == 0 and WORD in out.getvalue()
    web.press(f"/files/{file}/text", {"read": "never"})
    web.press(f"/files/{file}/text", {"read": "yes"})


def test_the_check_finds_what_it_looks_for(tmp_path: Path) -> None:
    (tmp_path / "text.db").write_bytes(SAID.encode())
    (tmp_path / "deep").mkdir()
    assert leaks(tmp_path) == []
    (tmp_path / "deep" / "a.log").write_text(f"x {WORD.upper()} y")
    (tmp_path / "b.json").write_bytes(SEARCHED.encode("utf-16"))
    (tmp_path / f"{NUMBER}.tmp").touch()
    assert sorted(leaks(tmp_path)) == [
        f"{NUMBER} in {NUMBER}.tmp", f"{SEARCHED} in b.json", f"{WORD} in a.log",
    ]  # fmt: skip
