"""A signed-in browser for the tests of the web page."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any, TypeVar

from httpx2 import Response
from sqlalchemy import Engine
from sqlalchemy.orm import Session
from starlette.testclient import TestClient

from magnet.api.app import create_app
from magnet.api.security import Keys
from magnet.api.services import Services
from magnet.core.clock import Clock, FakeClock
from magnet.core.config import Settings
from magnet.database.repositories.exclusions import load_exclusion_set
from magnet.engine.forget import forget
from magnet.engine.texts import TextStats
from magnet.privacy.pause import PauseControl
from magnet.privacy.redaction import PrivacyFilter
from magnet.text.permission import TextAccess, files_left_out, folders, turn_all_off
from magnet.text.store import TextStore, sweep

T = TypeVar("T")
PORT = 8765
HOME = f"http://127.0.0.1:{PORT}"
SECRET = b"s" * 64
NOW = 1_797_940_800_000  # 2026-12-22 12:00 UTC


class FakeControls:
    """Writes in the same way as the engine: one transaction per change."""

    def __init__(self, db: Engine) -> None:
        self.db = db
        self.writes = 0
        self.applied: list[Settings] = []
        self.exclusions_read = 0
        self.texts: TextStore | None = None  # a test that needs it puts it here
        self.stats = TextStats()

    def write(self, work: Callable[[Session], T]) -> T:
        self.writes += 1
        with Session(self.db, expire_on_commit=False) as session, session.begin():
            return work(session)

    def apply(self, settings: Settings) -> None:
        self.applied.append(settings)

    def exclusions_changed(self) -> None:
        self.exclusions_read += 1

    def text_changed(self, public_id: str | None = None) -> None:
        if self.texts is None:
            return
        with Session(self.db) as session:
            privacy = PrivacyFilter(load_exclusion_set(session))
            pause = PauseControl(self.texts.path.parent, FakeClock(NOW))
            access = TextAccess(privacy, pause, folders(session), left_out=files_left_out(session))
            sweep(session, self.texts, access.allowed, NOW, left_out=access.left_out)

    def forget_text(self) -> None:
        self.write(turn_all_off)
        if self.texts is not None:
            self.texts.clear()

    def text_stats(self) -> TextStats:
        return self.stats

    def forget(self, *, everything: bool) -> None:
        forget(self.write, everything=everything)


class FakeShell:
    def __init__(self) -> None:
        self.opened: list[tuple[str, str]] = []

    def open_file(self, path: str) -> None:
        self.opened.append(("file", path))

    def show_in_folder(self, path: str) -> None:
        self.opened.append(("in folder", path))

    def open_folder(self, path: str) -> None:
        self.opened.append(("folder", path))

    starts = "on"

    def autostart(self) -> str:
        return self.starts

    def set_autostart(self, on: bool) -> str:
        if self.starts != "blocked":
            self.starts = "on" if on else "off"
        return self.starts


class Browser:
    def __init__(self, db: Engine, settings: Settings, clock: Clock) -> None:
        self.keys = Keys(SECRET, clock)
        self.controls = FakeControls(db)
        self.shell = FakeShell()
        self.services = Services(settings, clock, self.controls, self.shell)
        self.app = create_app(self.services, self.keys, PORT)
        self.client = TestClient(self.app, base_url=HOME, follow_redirects=False)

    def sign_in(self) -> Browser:
        answer = self.client.get("/open", params={"token": self.keys.new_link_token()})
        assert answer.status_code == 303
        return self

    def csrf(self) -> str:
        found = re.search(r'name="csrf" content="([0-9a-f]{64})"', self.client.get("/").text)
        assert found is not None
        return found.group(1)

    def get(self, path: str, code: int = 200, **params: Any) -> str:
        answer = self.client.get(path, params=params or None)
        assert answer.status_code == code, answer.text
        return answer.text

    def post(self, path: str, data: dict[str, Any] | None = None, **headers: str) -> Response:
        return self.client.post(
            path, data={"csrf": self.csrf(), **(data or {})}, headers={"origin": HOME, **headers}
        )

    def press(self, path: str, data: dict[str, Any] | None = None, status: int = 200) -> Any:
        """A change made by the page's script: the answer is data."""
        answer = self.post(path, data, accept="application/json")
        assert answer.status_code == status, answer.text
        return answer.json()

    def close(self) -> None:
        self.client.close()
        self.services.close()
