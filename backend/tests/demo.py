"""An invented database for the page tests, and to look at the pages without real data."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from magnet.attribution import Candidate, Decision, Evidence, Family, Outcome
from magnet.core.observations import ContextEvent, OriginSource
from magnet.database.models import (
    ContextLogRow,
    FileEventSource,
    FileEventType,
    FileRow,
    ProjectRow,
)
from magnet.database.repositories import files as repo
from magnet.database.repositories.files import FileFacts, OriginData
from magnet.engine import decisions
from magnet.projects import registry
from magnet.projects.registry import ProjectChange
from magnet.search import index

MINUTE = 60_000
HOUR = 60 * MINUTE
DAY = 24 * HOUR
DOWNLOADS = r"C:\Users\sam\Downloads"


class Demo:
    def __init__(self, session: Session, now: int) -> None:
        self.s = session
        self.now = now

    def project(self, name: str, *folders: str, aliases: Sequence[str] = ()) -> int:
        change = ProjectChange(
            name=name, add_paths=[(f, None) for f in folders], add_aliases=list(aliases)
        )
        return registry.add(self.s, change, self.now - 30 * DAY)

    def place(self, name: str, *folders: str) -> int:
        change = ProjectChange(name=name, type="place", add_paths=[(f, None) for f in folders])
        return registry.add(self.s, change, self.now - 30 * DAY)

    def window(self, ts: int, process: str, title: str) -> None:
        self.s.add(
            ContextLogRow(
                ts=ts, event=ContextEvent.FOREGROUND, process_name=process, window_title=title
            )
        )

    def file(
        self,
        name: str,
        ago: int = 0,
        *,
        kind: str | None = "pdf",
        folder: str = DOWNLOADS,
        window: tuple[str, str] | None = None,
        host: str | None = None,
        **facts: Any,
    ) -> int:
        ts = self.now - ago
        if window:
            self.window(ts - 1, *window)
        origins = (
            (OriginData(OriginSource.ZONE_IDENTIFIER, zone_id=3, host_url=f"https://{host}/x"),)
            if host
            else ()
        )
        path = rf"{folder}\{name}"
        found = FileFacts(path=path, ts=ts, size=1, file_type=kind, origins=origins, **facts)
        file_id = repo.record_present(self.s, found, FileEventType.CREATED, FileEventSource.WATCHER)
        index.update(self.s, file_id)
        return file_id

    def decided(self, file_id: int, outcome: Outcome, *scores: tuple[int, float]) -> int:
        """Store a decision; ``scores`` are (project, score), best first."""
        file = self.s.get_one(FileRow, file_id)
        candidates = tuple(
            Candidate(
                p, x, (Evidence(p, Family.DIRECT, x, "Code had it open", window_title="app.py"),)
            )
            for p, x in scores
        )
        decision = Decision(
            outcome,
            "test-1",
            file.first_seen_at,
            project_id=scores[0][0] if outcome is Outcome.AUTO else None,
            candidates=candidates,
        )
        return decisions.store(self.s, file_id, decision, file.first_seen_at)

    def public(self, file_id: int) -> str:
        return self.s.get_one(FileRow, file_id).public_id

    def public_project(self, project_id: int) -> str:
        return self.s.get_one(ProjectRow, project_id).public_id


def fill(session: Session, now: int, home: Path | None = None) -> None:
    """A believable week: three projects, an inbox, files of every kind."""
    d = Demo(session, now)
    base = str(home) if home else r"C:\Users\sam"
    downloads = rf"{base}\Downloads"
    atlas = d.project("Atlas", r"C:\work\atlas", aliases=("atlas-web", "ATL"))
    harbor = d.project("Harbor", r"C:\work\harbor", aliases=("harbor.example.com",))
    stm = d.project("Smart Task Manager", r"C:\work\smart-task-manager", aliases=("STM",))

    guesses = [
        ("api-contract.pdf", "pdf", ("Code.exe", "routes.py - atlas - Visual Studio Code"),
         "github.com", ((atlas, 0.52), (harbor, 0.41))),
        ("Capture 14-02.png", "image", ("chrome.exe", "Board | Smart Task Manager"),
         None, ((stm, 0.55), (atlas, 0.44))),
        ("berth-schedule.xlsx", "spreadsheet", ("chrome.exe", "Berths - Harbor"),
         "harbor.example.com", ((harbor, 0.58),)),
        ("logo-final-v2.svg", "image", ("firefox.exe", "Icons for ports and ships"),
         "icons.example.org", ((harbor, 0.35), (stm, 0.31), (atlas, 0.28))),
        ("meeting notes with a very long name that goes on and on until nobody can read it.docx",
         "document", ("WINWORD.EXE", "Document1 - Word"), None, ((atlas, 0.29),)),
    ]  # fmt: skip
    for n, (name, kind, window, host, scores) in enumerate(guesses):
        f = d.file(name, n * 47 * MINUTE + 5 * MINUTE, kind=kind, folder=downloads,
                   window=window, host=host)  # fmt: skip
        d.decided(f, Outcome.UNSURE, *scores)
    for n in range(4):
        f = d.file(f"holiday_{n + 1}.jpg", DAY + n * MINUTE, kind="image",
                   folder=rf"{downloads}\Holiday")  # fmt: skip
        d.decided(f, Outcome.UNATTRIBUTED)
    ticket = d.file("train ticket.pdf", 3 * HOUR, folder=downloads, host="trains.example.com",
                    window=("firefox.exe", "Your booking"))  # fmt: skip
    d.decided(ticket, Outcome.UNATTRIBUTED)
    for n, (pid, folder) in enumerate(
        ((atlas, "atlas"), (harbor, "harbor"), (stm, "smart-task-manager")) * 5
    ):
        f = d.file(
            f"module_{n}.py",
            n * 9 * HOUR + HOUR,
            kind="code",
            folder=rf"C:\work\{folder}\src",
            window=("Code.exe", f"module_{n}.py - {folder} - Visual Studio Code"),
        )
        d.decided(f, Outcome.AUTO, (pid, 0.95))
    for n, (name, pid, score) in enumerate(
        (("brief.pdf", atlas, 0.84), ("tides.csv", harbor, 0.71), ("sprint-9.pdf", stm, 0.91))
    ):
        f = d.file(name, n * 20 * HOUR + 2 * HOUR, folder=downloads, host="mail.example.com",
                   window=("chrome.exe", f"{name} - inbox"))  # fmt: skip
        d.decided(f, Outcome.AUTO, (pid, score))
    old = d.file("before magnet.txt", 90 * DAY, kind="text", folder=downloads)
    session.get_one(FileRow, old).baseline = True
    lost = d.file("draft.docx", 2 * DAY, kind="document", folder=rf"{downloads}\Old")
    d.decided(lost, Outcome.UNATTRIBUTED)
    repo.record_deleted(session, rf"{downloads}\Old\draft.docx", now - DAY, FileEventSource.WATCHER)
    session.flush()
