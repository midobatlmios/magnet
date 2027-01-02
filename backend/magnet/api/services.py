"""What the web pages may use (architecture D6, D45).

Pages read through ``read()``: a session on a read-only connection, so no page can change
anything by mistake. Every change goes through ``write``, the engine's single writer. What
only the running engine can do is behind ``Controls``.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Protocol, TypeVar

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from magnet.core import settings_file
from magnet.core.clock import Clock
from magnet.core.config import Settings
from magnet.database.engine import read_only_url
from magnet.engine.texts import TextStats
from magnet.privacy.pause import PauseControl

T = TypeVar("T")


class Controls(Protocol):
    """The running engine, as far as the pages know it."""

    def write(self, work: Callable[[Session], T]) -> T: ...

    def apply(self, settings: Settings) -> None:
        """Use these settings from now on."""

    def exclusions_changed(self) -> None:
        """Read the exclusions again."""

    def text_changed(self, public_id: str | None = None) -> None:
        """Other folders are on, or this one file may (not) be read: sweep at once."""

    def forget_text(self) -> None:
        """Delete the text of all files, and turn all folders off."""

    def text_stats(self) -> TextStats | None:
        """How far reading the text is."""

    def forget(self, *, everything: bool) -> None:
        """Delete the recorded activity, or everything that was recorded."""


class Shell(Protocol):
    """What Windows does for the user. Takes paths from the database, never from a request."""

    def open_file(self, path: str) -> None: ...

    def show_in_folder(self, path: str) -> None: ...

    def open_folder(self, path: str) -> None: ...

    def autostart(self) -> str:
        """Does Magnet start when the user signs in? "on", "off", or "blocked" in Windows."""

    def set_autostart(self, on: bool) -> str: ...


class Services:
    def __init__(self, settings: Settings, clock: Clock, controls: Controls, shell: Shell) -> None:
        self.settings = settings
        self.clock = clock
        self.controls = controls
        self.shell = shell
        self.pause = PauseControl(settings.data_dir, clock)
        self._changing = threading.Lock()
        # Errors must not carry file names into the log.
        self._db = create_engine(read_only_url(settings.db_path), hide_parameters=True)

    @contextmanager
    def read(self) -> Iterator[Session]:
        with Session(self._db) as session:
            yield session

    def write(self, work: Callable[[Session], T]) -> T:
        return self.controls.write(work)

    def change_settings(self, **changes: settings_file.Value | None) -> None:
        """Save settings and use them at once. None: back to the standard value."""
        with self._changing:  # two open pages must not overwrite each other's change
            self.settings = settings_file.change(self.settings, changes, self.controls.apply)

    def close(self) -> None:
        self._db.dispose()
