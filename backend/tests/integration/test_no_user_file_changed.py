"""M6.9: whatever Magnet does, the user's files stay as they are (spec §2.4, gate of M6).

A home folder with all kinds of files is recorded, then the real engine works in it: first
look, new files, hashes, decisions, every page and form, the commands, backups, forgetting,
a restart. After that the folder must be exactly the same. ``tests/guard.py`` watches for
the same in all other tests.
"""

from __future__ import annotations

import io
import os
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.testclient import TestClient

import magnet
from magnet.api.app import create_app
from magnet.api.security import Keys
from magnet.api.services import Services
from magnet.cli import main
from magnet.core.config import Settings
from magnet.database.models import FileRow, FileStatus, ProjectRow
from magnet.engine.engine import MagnetEngine
from magnet.files import identity, metadata
from magnet.origin import zone_identifier
from magnet.privacy import pause
from magnet.text.permission import turn_on
from tests import user_files
from tests.fakes import FakeWindowApi
from tests.guard import guard
from tests.integration.test_engine import (  # noqa: F401 - fixtures
    db,
    file_row,
    hash_at_once,
    home,
    make_engine,
    settings,
    wait_for,
    windows,
)
from tests.integration.test_text_reading import read_at_once
from tests.user_files import differences, record
from tests.web import HOME, PORT, SECRET, Browser, FakeShell

pytestmark = pytest.mark.windows

READ, READ_ATTRIBUTES = 0x80000000, 0x80
SHARE_ALL, OPEN_EXISTING = 7, 3
OPENERS = (identity, metadata, zone_identifier)


class LiveBrowser(Browser):
    """Signed in at the running engine; remembers which addresses were used."""

    def __init__(self, engine: MagnetEngine) -> None:
        self.keys = Keys(SECRET, engine.clock)
        self.shell = FakeShell()  # opening a file is up to Windows and the user's programs
        self.services = Services(engine.settings, engine.clock, engine, self.shell)
        self.app = create_app(self.services, self.keys, PORT)
        self.client = TestClient(self.app, base_url=HOME, follow_redirects=False)
        self.used: set[tuple[str, str]] = set()
        self.sign_in()

    def look(self, route: str, code: int = 200, **values: Any) -> bytes:
        self.used.add(("get", route))
        answer = self.client.get(route.format(**values))
        assert answer.status_code == code, answer.text
        return answer.content

    def all_addresses(self) -> set[tuple[str, str]]:
        app: Any = self.app
        paths = app._app.openapi()["paths"]
        return {(method, path) for path, methods in paths.items() for method in methods}

    def send(self, route: str, data: dict[str, Any], **values: Any) -> None:
        self.used.add(("post", route))
        self.press(route.format(**values), data)


@pytest.fixture
def handles(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[tuple[str, int, int, int]]]:
    """How Magnet opens files through Windows: path, access, sharing, and "must exist"."""
    seen: list[tuple[str, int, int, int]] = []
    for module in OPENERS:
        real = module._k32.CreateFileW

        def spy(*args: Any, real: Any = real) -> Any:
            path, access, share, _, how, *_ = args
            seen.append((path, access, share, how))
            return real(*args)

        monkeypatch.setattr(module._k32, "CreateFileW", spy)
    yield seen


def command(*words: str) -> str:
    out = io.StringIO()
    assert main(list(words), out=out) == 0, out.getvalue()
    return out.getvalue()


def test_no_user_file_is_changed(
    settings: Settings,  # noqa: F811
    home: dict[str, Path],  # noqa: F811
    windows: FakeWindowApi,  # noqa: F811
    db: Callable[[], Session],  # noqa: F811
    handles: list[tuple[str, int, int, int]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MAGNET_DATA_DIR", str(settings.data_dir))
    monkeypatch.setattr("magnet.evaluation.snapshots.FOLDER", settings.data_dir / "snapshots")
    hash_at_once(monkeypatch)
    read_at_once(monkeypatch)
    everything = home["desktop"].parent
    work, down = everything / "work", home["downloads"]
    user_files.make(home, work)
    before = record(everything)

    def known(*names: str) -> bool:
        return all(file_row(db, name) is not None for name in names)

    def hashed(name: str) -> bool:
        with db() as s:
            query = select(FileRow.sha256).where(FileRow.original_name == name)
            return s.scalar(query) is not None

    engine = make_engine(settings, home, windows).start()
    try:
        # --- the first look at what is there
        assert wait_for(lambda: known("film.mp4", "read only.md", "inside.csv"))
        assert differences(before, record(everything)) == []

        # --- the text of the files, at their usual place and in every kind
        engine.write(lambda s: turn_on(s, str(down)))
        engine._sweep_text()
        texts = engine.parts.texts
        assert texts is not None
        assert wait_for(lambda: texts.stats.read > 0 and not texts.stats.waiting, 90)
        assert differences(before, record(everything)) == []

        # --- the user works, then Magnet with what the user did
        command("project", "add", "Atlas", "--path", str(work / "atlas"))
        user_files.download(down / "atlas-main.zip")
        (down / "photo 2.jpg").write_bytes((down / "photo.jpg").read_bytes())
        (down / "report atlas.docx").write_bytes(user_files.document())
        (home["screenshots"] / "Screenshot 2026-12-24 120000.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        (down / "folder" / "deep" / "inside.csv").rename(work / "atlas" / "inside.csv")
        (down / "old.txt").unlink()
        before = record(everything)
        new = ("atlas-main.zip", "photo 2.jpg", "report atlas.docx")
        assert wait_for(lambda: known(*new, "Screenshot 2026-12-24 120000.png"))
        moved = str(work / "atlas" / "inside.csv")
        assert wait_for(
            lambda: (row := file_row(db, "inside.csv")) is not None and row.current_path == moved
        )
        assert wait_for(lambda: all(hashed(name) for name in new), 40)
        assert differences(before, record(everything)) == []

        use_every_page(engine, db, home, work)
        assert differences(before, record(everything)) == []

        use_the_commands(work)
        assert differences(before, record(everything)) == []
    finally:
        engine.stop()

    # --- and again, over files it knows; then everything it recorded is deleted
    engine = make_engine(settings, home, windows).start()
    try:
        assert wait_for(lambda: engine.parts.catch_up is not None)
        engine.forget(everything=False)
        engine.forget(everything=True)
    finally:
        engine.stop()
    assert differences(before, record(everything)) == []

    on_files = [h for h in handles if Path(h[0]).is_relative_to(everything)]
    assert len(on_files) > 50
    assert {(access, share, how) for _, access, share, how in on_files} == {
        (READ, SHARE_ALL, OPEN_EXISTING),
        (READ_ATTRIBUTES, SHARE_ALL, OPEN_EXISTING),
    }


def use_every_page(
    engine: MagnetEngine,
    db: Callable[[], Session],  # noqa: F811
    home: dict[str, Path],  # noqa: F811
    work: Path,
) -> None:
    web = LiveBrowser(engine)
    try:
        with db() as s:
            rows = s.scalars(select(FileRow).where(FileRow.status == FileStatus.PRESENT)).all()
            files = {row.original_name: row.public_id for row in rows}
            atlas = s.scalars(select(ProjectRow.public_id)).one()
        for page in ("/", "/inbox", "/search", "/projects", "/settings", "/accuracy"):
            web.look(page)
        web.look("/accuracy/sample", 303)
        for name, one in files.items():
            web.look("/files/{public_id}", public_id=one)
            shown = web.client.get(f"/files/{one}/content")
            assert shown.status_code in (200, 404), name
            web.send("/files/{public_id}/open", {}, public_id=one)
            web.send("/files/{public_id}/folder", {}, public_id=one)
        assert (
            web.look("/files/{public_id}/content", public_id=files["photo.jpg"])
            == (home["downloads"] / "photo.jpg").read_bytes()
        )

        chosen = {"answer": "chosen", "project": atlas}
        zipped, report, photo = (
            files[n] for n in ("atlas-main.zip", "report atlas.docx", "photo 2.jpg")
        )
        web.send("/files/{public_id}/answer", chosen, public_id=zipped)
        web.send("/inbox/answer", {"file": [report], **chosen})
        web.look("/inbox/again/{at}", 303, at=1)
        web.send("/accuracy/sample", {"file": photo, **chosen})
        web.send("/inbox/leave-out-folder", {"like": files["Screenshot 2026-12-24 120000.png"]})

        web.send("/projects", {"name": "Harbor", "folder": str(work / "harbor")})
        web.look("/projects/{public_id}", public_id=atlas)
        web.send("/projects/{public_id}", {"add_alias": "atlas app"}, public_id=atlas)
        web.send("/projects/{public_id}", {"remove_folder": str(work / "atlas")}, public_id=atlas)
        web.send("/projects/{public_id}", {"add_folder": str(work / "atlas")}, public_id=atlas)

        web.send("/pause", {"minutes": "60"})
        web.send("/resume", {})
        web.send("/settings/start", {"autostart": "off"})
        web.send("/settings/folders", {"add": str(work)})
        web.send("/settings/folders", {"remove": str(work)})
        web.send("/settings/roots", {"add": str(work), "depth": "3"})
        web.send("/settings/exclusions", {"kind": "path", "pattern": str(work / "harbor")})
        web.send("/files/{public_id}/text", {"read": "never"}, public_id=photo)
        web.send("/files/{public_id}/text", {"read": "yes"}, public_id=photo)
        web.send("/settings/text", {"folder": str(home["downloads"] / "folder"), "do": "out"})
        web.send("/settings/text", {"off": str(home["downloads"])})
        web.send("/settings/text", {"folder": str(home["downloads"]), "do": "on"})
        web.send("/settings/text", {"delete": "all"})
        web.send("/settings/titles", {"days": "30"})
        web.send("/settings/learned", {"forget": "domain:github.com"})
        web.send("/settings/thresholds", {"standard": "1"})
        web.send("/settings/delete", {"what": "activity", "sure": "1"})
        assert web.used == web.all_addresses(), "a page this test does not use"
    finally:
        web.close()


def use_the_commands(work: Path) -> None:
    command("status")
    command("search", "atlas")
    command("project", "list")
    command("project", "root", "add", str(work))
    command("project", "discover")
    command("project", "refresh")
    command("project", "history", "Atlas")
    command("reattribute", "--all")
    command("eval", "snapshot")
    command("db", "backups")


# ------------------------------------------------------------------ can the test see it?


def _a_moment(folder: Path) -> None:
    (folder / "for a moment.tmp").touch()
    (folder / "for a moment.tmp").unlink()


def _same_size_same_time(folder: Path) -> None:
    file = folder / "invoice.pdf"
    st = file.stat()
    file.write_bytes(b"x" * st.st_size)
    os.utime(file, ns=(st.st_atime_ns, st.st_mtime_ns))


def _there_and_back(folder: Path) -> None:
    (folder / "invoice.pdf").chmod(0o444)
    (folder / "invoice.pdf").chmod(0o666)


@pytest.mark.parametrize("change", [_a_moment, _same_size_same_time, _there_and_back])
def test_the_record_shows_changes_that_are_easy_to_miss(
    home: dict[str, Path],  # noqa: F811
    tmp_path: Path,
    change: Callable[[Path], None],
) -> None:
    user_files.make(home, tmp_path / "work")
    before = record(home["downloads"])
    assert differences(before, record(home["downloads"])) == []  # looking changes nothing
    change(home["downloads"])
    assert differences(before, record(home["downloads"])) != []


def test_the_watch_over_all_tests_sees_magnets_own_code(tmp_path: Path) -> None:
    path = tmp_path / "thesis.docx"
    path.touch()
    code = "path.read_bytes(); path.unlink(); path.write_bytes(b''); path.rename(path.parent / 'x')"
    exec(compile(code, pause.__file__, "exec"), {"path": path})  # noqa: S102 - as if in Magnet
    seen, guard.found = guard.found, []
    assert [line.split(": ")[0] for line in seen] == [
        "open without sharing",
        "os.remove",
        "write",
        "os.rename",
        "replace",
    ]


def test_only_these_modules_open_files_through_windows() -> None:
    """The ones whose calls are checked above."""
    root = Path(magnet.__file__).parent
    found = {
        p.relative_to(root).as_posix()
        for p in root.rglob("*.py")
        if "CreateFile" in p.read_text(encoding="utf-8")
    }
    assert found == {Path(m.__file__ or "").relative_to(root).as_posix() for m in OPENERS}
