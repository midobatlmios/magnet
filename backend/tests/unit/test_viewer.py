"""``magnet view``: local-only access, escaping, every page renders (read-only)."""

from __future__ import annotations

import http.client
import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from magnet.api import viewer_data as data
from magnet.api.viewer import COOKIE, Viewer
from magnet.core.clock import FakeClock
from magnet.core.config import Settings, load_settings
from magnet.core.observations import ContextEvent
from magnet.database.engine import create_db_engine
from magnet.database.models import ContextLogRow, FileEventSource, FileEventType, OriginSource
from magnet.database.repositories import files as repo

NOW = 1_780_000_000_000
EVIL = '<script>alert("x")</script>.pdf'


@pytest.fixture
def settings(tmp_path: Path, migrated_db: Path) -> Settings:
    s = load_settings(data_dir=tmp_path / "data")
    s.data_dir.mkdir(parents=True)
    shutil.copyfile(migrated_db, s.db_path)
    eng = create_db_engine(s.db_path)
    with Session(eng) as ses, ses.begin():
        repo.record_present(
            ses,
            repo.FileFacts(
                path=rf"C:\U\Downloads\{EVIL}",
                ts=NOW - 60_000,
                size=2048,
                fs_modified_at=NOW - 61_000,
                origins=(
                    repo.OriginData(
                        OriginSource.ZONE_IDENTIFIER, zone_id=3, host_url="https://ex.com/f"
                    ),
                ),
            ),
            FileEventType.CREATED,
            FileEventSource.WATCHER,
        )
        ses.add_all(
            [
                ContextLogRow(
                    ts=NOW - 50_000,
                    event=ContextEvent.FOREGROUND,
                    process_name="Code.exe",
                    window_title="<b>api.ts</b>",
                ),
                ContextLogRow(ts=NOW - 30_000, event=ContextEvent.IDLE_START),
                ContextLogRow(ts=NOW - 20_000, event=ContextEvent.FOREGROUND, excluded=True),
            ]
        )
    eng.dispose()
    return s


@pytest.fixture
def viewer(settings: Settings) -> Iterator[Viewer]:
    v = Viewer(settings, port=0, clock=FakeClock(NOW))
    v.serve_in_thread()
    yield v
    v.close()


def get(
    v: Viewer, path: str, *, cookie: str | None = None, host: str | None = None
) -> tuple[int, str, dict[str, str]]:
    con = http.client.HTTPConnection("127.0.0.1", v.port, timeout=10)
    headers = {"Host": host or f"127.0.0.1:{v.port}"}
    if cookie:
        headers["Cookie"] = f"{COOKIE}={cookie}"
    con.request("GET", path, headers=headers)
    r = con.getresponse()
    body = r.read().decode("utf-8")
    con.close()
    return r.status, body, dict(r.getheaders())


def test_needs_the_secret(viewer: Viewer) -> None:
    assert get(viewer, "/")[0] == 403
    assert get(viewer, "/files", cookie="wrong")[0] == 403
    status, _, headers = get(viewer, f"/?t={viewer.secret}")
    assert status == 303 and "HttpOnly" in headers["Set-Cookie"]
    assert "SameSite=Strict" in headers["Set-Cookie"]


def test_rejects_foreign_host(viewer: Viewer) -> None:
    """DNS rebinding: a page on evil.example resolving to 127.0.0.1 gets nothing."""
    assert get(viewer, "/", cookie=viewer.secret, host=f"evil.example:{viewer.port}")[0] == 403


@pytest.mark.parametrize("path", ["/", "/files", "/files?all=1", "/activity", "/gate"])
def test_pages_render_and_escape(viewer: Viewer, path: str) -> None:
    status, body, headers = get(viewer, path, cookie=viewer.secret)
    assert status == 200
    assert "<script>" not in body and "<b>api.ts</b>" not in body  # escaped
    assert "default-src 'none'" in headers["Content-Security-Policy"]


def test_file_page_shows_history_and_origin(viewer: Viewer, settings: Settings) -> None:
    with data.connect(settings) as con:
        item = data.recent_files(con)[0]
    assert item.origin == "downloaded from https://ex.com/f"
    status, body, _ = get(viewer, f"/file?id={item.public_id}", cookie=viewer.secret)
    assert status == 200 and "&lt;script&gt;" in body and "https://ex.com/f" in body
    assert get(viewer, "/file?id=nope", cookie=viewer.secret)[1].count("Not found") == 1


def test_activity_segments(settings: Settings) -> None:
    with data.connect(settings) as con:
        segs = data.activity(con, NOW - 3_600_000, NOW + 1, NOW)
    assert [(s.kind, s.app, s.seconds) for s in segs] == [
        ("window", "Code.exe", 20),
        ("idle", None, 10),
        ("excluded", None, 20),
    ]
    assert data.app_totals(segs) == [("Code.exe", 20)]


def test_viewer_never_writes(settings: Settings, viewer: Viewer) -> None:
    before = settings.db_path.read_bytes()
    for path in ("/", "/files", "/activity", "/gate"):
        get(viewer, path, cookie=viewer.secret)
    assert settings.db_path.read_bytes() == before
