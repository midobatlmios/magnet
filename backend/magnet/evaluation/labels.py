"""The hand-labelled files: which project a file really belongs to (spec §11.3).

``labels.json`` is kept in git, so it holds only random public IDs and times: no file
name, path or project name. Folders never asked about are the user's own paths and live
next to it in ``skip_folders.txt``, which git ignores.

What the user answers in Magnet itself (inbox, sample, file page) is a label too: the set
grows by using Magnet (``with_answers``). Those answers stay in the database.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path, PureWindowsPath

from sqlalchemy import func, inspect, select
from sqlalchemy.orm import Session

from magnet.collectors.downloads import is_temp_name
from magnet.core.errors import MagnetError
from magnet.core.observations import ContextEvent, OriginSource
from magnet.database.models import (
    AttributionRow,
    ContextLogRow,
    FileEventRow,
    FileEventSource,
    FileOriginRow,
    FileRow,
    ProjectRow,
    ReviewRow,
    ReviewVerdict,
    ReviewVia,
)
from magnet.database.repositories.attributions import current_project
from magnet.projects.merge import merged

LABELS_FILE = "labels.json"
SKIP_FILE = "skip_folders.txt"
GROUP_GAP_MS = 2 * 60_000

_WINDOW_EVENTS = (ContextEvent.FOREGROUND, ContextEvent.TITLE_CHANGE, ContextEvent.POLL)


# ------------------------------------------------------------------ stored labels


@dataclass(frozen=True, slots=True)
class Label:
    project: str | None  # project public_id; None = belongs to no project
    labelled_at: int
    # Files answered together (e.g. one unpacked zip) share this. They are one human
    # judgement, so metrics can avoid counting them as independent.
    group: str | None = None
    confirmed: bool = False  # the user was asked again and answered again


class LabelStore:
    def __init__(self, folder: Path) -> None:
        self._folder = folder
        self._path = folder / LABELS_FILE
        self.labels: dict[str, Label] = {}  # file public_id -> label
        if self._path.exists():
            try:
                data = json.loads(self._path.read_text(encoding="utf-8"))
                self.labels = {k: Label(**v) for k, v in data["labels"].items()}
            except (ValueError, KeyError, TypeError, AttributeError) as exc:
                # never start over an unreadable file: the next save would erase it
                raise MagnetError(f"cannot read the labels in {self._path}: {exc}") from exc

    def set(self, files: Sequence[str], project: str | None, now_ms: int) -> None:
        group = files[0] if len(files) > 1 else None
        for f in files:
            self.labels[f] = Label(project, now_ms, group, confirmed=f in self.labels)
        self.save()

    def restore(self, previous: dict[str, Label | None]) -> None:
        """Undo: put back what was there before."""
        for f, label in previous.items():
            if label is None:
                self.labels.pop(f, None)
            else:
                self.labels[f] = label
        self.save()

    def save(self) -> None:
        self._folder.mkdir(parents=True, exist_ok=True)
        labels = {k: asdict(v) for k, v in sorted(self.labels.items())}
        for label in labels.values():
            if not label["confirmed"]:
                del label["confirmed"]
        data = {"version": 1, "labels": labels}
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8", newline="\n")
        tmp.replace(self._path)

    def judgements(self) -> int:
        """Labels with each group counted once."""
        return len({label.group or f for f, label in self.labels.items()})

    def skip_folders(self) -> list[str]:
        path = self._folder / SKIP_FILE
        if not path.exists():
            return []
        return [x.strip() for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]

    def add_skip_folder(self, folder: str) -> None:
        folders = self.skip_folders()
        if folder.casefold() not in {f.casefold() for f in folders}:
            self._folder.mkdir(parents=True, exist_ok=True)
            text = "\n".join([*folders, folder]) + "\n"
            (self._folder / SKIP_FILE).write_text(text, encoding="utf-8")


# ------------------------------------------------------------------ answers given in Magnet


@dataclass(frozen=True, slots=True)
class Answer:
    """The newest thing the user said about a file's current decision."""

    file: str  # public_id
    at: int
    via: ReviewVia
    project_id: int | None  # as it counts now (D29); None = no project
    skipped: bool  # "leave it out"


def answers(session: Session) -> dict[str, Answer]:
    if not inspect(session.connection()).has_table(ReviewRow.__tablename__):
        return {}  # a database from before M3.11
    gone = merged(session)
    rows = session.execute(
        select(ReviewRow, AttributionRow.project_id, FileRow.public_id)
        .join(AttributionRow, AttributionRow.id == ReviewRow.attribution_id)
        .join(FileRow, FileRow.id == AttributionRow.file_id)
        .where(AttributionRow.superseded_by.is_(None))
        .order_by(ReviewRow.reviewed_at, ReviewRow.id)  # the newest one stays
    )
    found = {}
    for review, decided, file in rows:
        right = review.verdict is ReviewVerdict.CORRECT
        found[file] = Answer(
            file=file,
            at=review.reviewed_at,
            via=review.via,
            project_id=current_project(decided if right else review.correct_project_id, gone),
            skipped=review.verdict is ReviewVerdict.SKIPPED,
        )
    return found


def with_answers(session: Session, labels: Mapping[str, Label]) -> dict[str, Label]:
    """The hand-made labels and the answers given in Magnet; the newest one counts."""
    given = answers(session).values()
    together = Counter(a.at for a in given)  # answered in one go: one judgement (D23)
    public = {
        p.id: p.public_id for p in session.execute(select(ProjectRow.id, ProjectRow.public_id))
    }
    found = dict(labels)
    for a in given:
        old = found.get(a.file)
        if old is not None and old.labelled_at >= a.at:
            continue
        found.pop(a.file, None)
        if not a.skipped:
            project = None if a.project_id is None else public[a.project_id]
            found[a.file] = Label(project, a.at, f"answer {a.at}" if together[a.at] > 1 else None)
    return found


# ------------------------------------------------------------------ files to label


@dataclass(frozen=True, slots=True)
class Item:
    file_id: int
    public_id: str
    path: str  # where it arrived
    current_path: str
    arrived_at: int
    live: bool
    file_type: str | None

    @property
    def folder(self) -> str:
        return str(PureWindowsPath(self.path).parent)


def eligible(session: Session, skip_folders: Iterable[str] = ()) -> list[Item]:
    """Files Magnet would have to decide on, oldest first.

    Not: files from before Magnet (D17), files that arrived inside a project folder
    (trivially known, D1a), unfinished downloads, the user's skipped folders, and files
    the user left out in Magnet.
    """
    skipped = tuple(f.rstrip("\\/").casefold() + "\\" for f in skip_folders)
    left_out = {a.file for a in answers(session).values() if a.skipped}
    items: list[Item] = []
    first = (
        select(FileEventRow.file_id, func.min(FileEventRow.id).label("id"))
        .group_by(FileEventRow.file_id)
        .subquery()
    )
    rows = session.execute(
        select(FileRow, FileEventRow.new_path, FileEventRow.source)
        .outerjoin(first, first.c.file_id == FileRow.id)
        .outerjoin(FileEventRow, FileEventRow.id == first.c.id)
        .where(FileRow.baseline.is_(False), FileRow.in_project_path.is_(False))
        .order_by(FileRow.first_seen_at, FileRow.id)
    )
    for row, arrived_as, source in rows:
        path = arrived_as or row.current_path
        if (
            row.public_id in left_out
            or is_temp_name(row.current_path)
            or path.casefold().startswith(skipped)
        ):
            continue
        items.append(
            Item(
                file_id=row.id,
                public_id=row.public_id,
                path=path,
                current_path=row.current_path,
                arrived_at=row.first_seen_at,
                live=source is FileEventSource.WATCHER,
                file_type=row.file_type,
            )
        )
    return items


def group(items: Sequence[Item], watched: Iterable[str]) -> list[list[Item]]:
    """Files that landed together in the same subfolder are asked about once.

    Never files lying directly in a watched folder: two downloads a minute apart can
    belong to different projects.
    """
    roots = {w.rstrip("\\/").casefold() for w in watched}
    groups: list[list[Item]] = []
    latest: dict[str, list[Item]] = {}
    for item in items:
        key = item.folder.casefold()
        current = latest.get(key)
        if (
            key not in roots
            and current is not None
            and item.arrived_at - current[-1].arrived_at <= GROUP_GAP_MS
        ):
            current.append(item)
        else:
            latest[key] = [item]
            groups.append(latest[key])
    return groups


@dataclass(frozen=True, slots=True)
class Hints:
    """What helps a person remember. Not shown to the engine."""

    url: str | None = None
    referrer: str | None = None
    window: str | None = None  # in front when the file arrived


def hints(session: Session, item: Item) -> Hints:
    zone = session.scalars(
        select(FileOriginRow).where(
            FileOriginRow.file_id == item.file_id,
            FileOriginRow.source == OriginSource.ZONE_IDENTIFIER,
        )
    ).first()
    window: str | None = None
    if item.live:  # otherwise the arrival time is only when it was noticed
        w = session.scalars(
            select(ContextLogRow)
            .where(ContextLogRow.ts <= item.arrived_at, ContextLogRow.event.in_(_WINDOW_EVENTS))
            .order_by(ContextLogRow.ts.desc(), ContextLogRow.id.desc())
            .limit(1)
        ).first()
        if w is not None and w.excluded:
            window = "(private app)"
        elif w is not None:
            window = w.window_title or w.process_name
    return Hints(zone.host_url if zone else None, zone.referrer_url if zone else None, window)
