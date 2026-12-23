"""The files that wait for the user, and what the user says about a file (spec §8.1, D46).

In the inbox is every file whose current decision left the project open ("unsure" or
"unattributed") and that nobody has judged yet. An answer is about the file, whatever
Magnet had decided; ``answer`` turns it into the review of the current decision:

- a project, or "no project": "correct" if that is what was decided, else "incorrect";
- ``SKIP`` ("leave it out"): "skipped". It leaves the inbox and counts for nothing: not
  in the accuracy, not in what Magnet learns.

Nothing is overwritten (D34). A file can be answered again; the newest answer counts.

Files of the same kind that came to the same folder shortly after each other are one
question (``Group``, D53): twelve screenshots of one lesson need one answer, not twelve.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import PureWindowsPath

from sqlalchemy import ColumnElement, Row, and_, exists, func, select
from sqlalchemy.orm import Session

from magnet.attribution import Decision
from magnet.attribution.explanations import explain, from_json
from magnet.core.errors import MagnetError
from magnet.database.models import (
    AttributionOutcome,
    AttributionRow,
    FileRow,
    FileStatus,
    ProjectRow,
    ReviewRow,
    ReviewVerdict,
    ReviewVia,
)
from magnet.database.repositories import attributions
from magnet.database.repositories.attributions import current_project
from magnet.projects.merge import merged
from magnet.projects.registry import is_place
from magnet.search.query import FoundFile, details, project_folders, project_names

OPEN = (AttributionOutcome.UNSURE, AttributionOutcome.UNATTRIBUTED)
SKIP = "skip"
NO_PROJECT = "none"
LIMIT = 50  # questions on a page
GROUP_GAP_MS = 30 * 60_000  # a longer pause between two files starts a new group
GROUP_MAX = 60  # one key answers no more files than this
# Names that a program gives, so that a picture of one and of another are not one group.
_SERIES = re.compile(r"(screenshot|capture d|whatsapp|img|dsc|photo)")


@dataclass(frozen=True, slots=True)
class Choice:
    project: str  # public id
    name: str
    score: float | None  # None: Magnet saw nothing that points to it


@dataclass(frozen=True, slots=True)
class Item:
    """A file with everything needed to say which project it belongs to."""

    file: FoundFile
    choices: tuple[Choice, ...]  # Magnet's candidates first, then the other projects
    explanation: tuple[str, ...]
    skipped: bool = False


@dataclass(frozen=True, slots=True)
class Group:
    """Files that are asked about together. Most groups hold one file."""

    items: tuple[Item, ...]  # newest first, never empty
    choices: tuple[Choice, ...]  # a score is the mean over the files

    @property
    def unsure(self) -> int:
        return sum(i.file.outcome is AttributionOutcome.UNSURE for i in self.items)


@dataclass(frozen=True, slots=True)
class FolderCount:
    folder: str
    files: int
    like: str  # public id of one of them


@dataclass(frozen=True, slots=True)
class Inbox:
    groups: tuple[Group, ...]  # the first ones: with a guess, then the others; newest first
    unsure: int
    unattributed: int
    gone: int  # they wait too, but are not on the disk any more
    folders: tuple[FolderCount, ...]  # where several unattributed files lie

    @property
    def total(self) -> int:
        return self.unsure + self.unattributed

    @property
    def items(self) -> tuple[Item, ...]:
        return tuple(i for g in self.groups for i in g.items)


def _waiting() -> ColumnElement[bool]:
    reviewed = select(ReviewRow.id).where(ReviewRow.attribution_id == AttributionRow.id)
    return and_(
        AttributionRow.superseded_by.is_(None),
        AttributionRow.outcome.in_(OPEN),
        ~reviewed.exists(),
    )


def waiting(session: Session) -> int:
    """How many files wait: the number next to "Inbox"."""
    query = (
        select(func.count())
        .select_from(AttributionRow)
        .join(FileRow, FileRow.id == AttributionRow.file_id)
        .where(_waiting(), FileRow.status == FileStatus.PRESENT)
    )
    return session.scalar(query) or 0


type _Waiting = Row[int, str, str, AttributionOutcome, int]


def _rows(session: Session, *, gone: bool) -> Sequence[_Waiting]:
    there = FileRow.status == FileStatus.PRESENT
    return session.execute(
        select(
            FileRow.id,
            FileRow.public_id,
            FileRow.current_path,
            AttributionRow.outcome,
            FileRow.first_seen_at,
        )
        .join(AttributionRow, AttributionRow.file_id == FileRow.id)
        .where(_waiting(), ~there if gone else there)
        .order_by(FileRow.first_seen_at.desc(), FileRow.id.desc())
    ).all()


def _alike(path: str) -> tuple[str, str, str]:
    """Folder, extension, and who named it: the same for files of one group."""
    p = PureWindowsPath(path.casefold())
    series = _SERIES.match(p.name)
    return str(p.parent), p.suffix, series.group() if series else ""


def _grouped(rows: Sequence[_Waiting]) -> list[list[_Waiting]]:
    """``rows`` newest first → groups: those with a guess first, then newest first."""
    groups: list[list[_Waiting]] = []
    open_: dict[tuple[str, str, str], list[_Waiting]] = {}
    for row in rows:
        key = _alike(row.current_path)
        group = open_.get(key)
        if (
            group is None
            or len(group) >= GROUP_MAX
            or group[-1].first_seen_at - row.first_seen_at > GROUP_GAP_MS
        ):
            group = open_[key] = []
            groups.append(group)
        group.append(row)
    return sorted(groups, key=lambda g: all(r.outcome is not AttributionOutcome.UNSURE for r in g))


def _folder(path: str) -> str:
    return str(PureWindowsPath(path).parent)


def inbox(session: Session, *, gone: bool = False, limit: int = LIMIT) -> Inbox:
    rows = _rows(session, gone=gone)
    folders: defaultdict[str, list[_Waiting]] = defaultdict(list)
    for row in rows:
        if row.outcome is AttributionOutcome.UNATTRIBUTED:
            folders[_folder(row.current_path).casefold()].append(row)
    unsure = sum(row.outcome is AttributionOutcome.UNSURE for row in rows)
    counts = [
        FolderCount(_folder(found[0].current_path), len(found), found[0].public_id)
        for found in folders.values()
        if len(found) > 1
    ]
    return Inbox(
        groups=_groups(session, [[row.id for row in g] for g in _grouped(rows)[:limit]]),
        unsure=unsure,
        unattributed=len(rows) - unsure,
        gone=0 if gone else len(_rows(session, gone=True)),
        folders=tuple(sorted(counts, key=lambda f: -f.files)),
    )


def _groups(session: Session, groups: list[list[int]]) -> tuple[Group, ...]:
    found = {i.file.id: i for i in items(session, [one for g in groups for one in g])}
    return tuple(_group(tuple(found[one] for one in g)) for g in groups)


def _group(files: tuple[Item, ...]) -> Group:
    if len(files) == 1:
        return Group(files, files[0].choices)
    score: dict[str, float] = {}
    for i in files:
        for c in i.choices:
            if c.score is not None:
                score[c.project] = score.get(c.project, 0.0) + c.score
    choices = [
        Choice(c.project, c.name, score[c.project] / len(files) if c.project in score else None)
        for c in {c.project: c for i in files for c in i.choices}.values()
    ]
    # A stable sort: those without a score keep their order.
    return Group(files, tuple(sorted(choices, key=lambda c: -(c.score or 0))))


def answered_at(session: Session, ms: int) -> Group | None:
    """The files whose newest answer was given at ``ms``, to answer them again."""
    latest = select(func.max(ReviewRow.id)).group_by(ReviewRow.attribution_id)
    ids = session.scalars(
        select(AttributionRow.file_id)
        .join(ReviewRow, ReviewRow.attribution_id == AttributionRow.id)
        .join(FileRow, FileRow.id == AttributionRow.file_id)
        .where(ReviewRow.id.in_(latest), ReviewRow.reviewed_at == ms)
        .order_by(FileRow.first_seen_at.desc(), FileRow.id.desc())
    ).all()
    return _group(items(session, list(ids))) if ids else None


def projects(session: Session) -> list[Choice]:
    """Everything a file can be given to: what you answer most first, so that it has a key,
    then the projects, then the places."""
    gone = merged(session)
    answers = Counter(
        row.correct_project_id
        for row in session.execute(
            select(ReviewRow.correct_project_id, ReviewRow.reviewed_at).distinct()
        )
    )
    rows = session.scalars(select(ProjectRow).where(ProjectRow.archived.is_(False)))
    found = [p for p in rows if p.id not in gone]
    found.sort(key=lambda p: (-answers[p.id], is_place(p.type), p.name.casefold()))
    return [Choice(p.public_id, p.name, None) for p in found]


def items(session: Session, file_ids: list[int]) -> tuple[Item, ...]:
    """These files, in this order."""
    gone = merged(session)
    names = project_names(session, gone)
    public = {
        r.id: r.public_id for r in session.execute(select(ProjectRow.id, ProjectRow.public_id))
    }
    others = projects(session)
    decided = {
        row.file_id: row
        for row in session.scalars(
            select(AttributionRow).where(
                AttributionRow.file_id.in_(file_ids), AttributionRow.superseded_by.is_(None)
            )
        )
    }
    found = []
    for file in details(session, file_ids, project_folders(session), names):
        row = decided.get(file.id)
        decision = _load(row)
        choices = _candidates(decision, gone, names, public)
        listed = {c.project for c in choices}
        last = attributions.latest_review(session, row.id) if row is not None else None
        found.append(
            Item(
                file=file,
                choices=(*choices, *(c for c in others if c.project not in listed)),
                explanation=tuple(explain(decision, names)) if decision is not None else (),
                skipped=last is not None and last.verdict is ReviewVerdict.SKIPPED,
            )
        )
    return tuple(found)


def _load(row: AttributionRow | None) -> Decision | None:
    if row is None:
        return None
    try:
        return from_json(row.candidates_json)
    except (ValueError, KeyError, TypeError):
        return None  # its text was replaced by retention (D34)


def _candidates(
    decision: Decision | None,
    gone: Mapping[int, int],
    names: Mapping[int, str],
    public: Mapping[int, str],
) -> list[Choice]:
    best: dict[int, Choice] = {}
    for c in decision.candidates if decision is not None else ():
        now = gone.get(c.project_id, c.project_id)
        if now in names:  # best first, so the first of two merged projects counts
            best.setdefault(now, Choice(public[now], names[now], c.score))
    return list(best.values())


# ------------------------------------------------------------------ answers


@dataclass(frozen=True, slots=True)
class Answered:
    files: int
    name: str  # of the first file
    project: str | None
    at: int  # names this answer, see answered_at

    def __str__(self) -> str:
        what = self.name if self.files == 1 else f"{self.files} files"
        return f"{what}: {self.project}" if self.project else what


def file_id(session: Session, public_id: str) -> int:
    found = session.scalar(select(FileRow.id).where(FileRow.public_id == public_id))
    if found is None:
        raise MagnetError("no such file")
    return found


def answer(
    session: Session, files: Sequence[str], said: str, via: ReviewVia, now_ms: int
) -> Answered:
    """Record what the user said about these files (public ids): the public id of a
    project, ``NO_PROJECT`` or ``SKIP``. Files answered together have the same time and
    count as one judgement in the accuracy (D23)."""
    if not files:
        raise MagnetError("no file is selected")
    gone = merged(session)
    project = None
    if said not in (NO_PROJECT, SKIP):
        project = session.scalars(select(ProjectRow).where(ProjectRow.public_id == said)).first()
        if project is None or project.id in gone:
            raise MagnetError("this project does not exist any more")
    while session.scalar(select(exists().where(ReviewRow.reviewed_at == now_ms))):
        now_ms += 1  # an answer given on its own is a judgement of its own
    first = ""
    ids = [file_id(session, public_id) for public_id in dict.fromkeys(files)]
    for one in ids:
        row = attributions.current(session, one)
        if row is None:
            raise MagnetError("Magnet made no decision about this file, so it cannot be judged")
        first = first or PureWindowsPath(session.get_one(FileRow, one).current_path).name
        wanted = None if project is None else project.id
        verdict = _verdict(row, said, wanted, gone)
        named = row.project_id if verdict is ReviewVerdict.CORRECT else wanted
        last = attributions.latest_review(session, row.id)
        if last is None or (last.verdict, last.correct_project_id) != (verdict, named):
            attributions.review(session, row.id, verdict, named, via, now_ms)
    return Answered(len(ids), first, project.name if project is not None else None, now_ms)


def _verdict(
    row: AttributionRow, said: str, wanted: int | None, gone: dict[int, int]
) -> ReviewVerdict:
    if said == SKIP:
        return ReviewVerdict.SKIPPED
    same = wanted == current_project(row.project_id, gone)
    return ReviewVerdict.CORRECT if same else ReviewVerdict.INCORRECT


def leave_out_folder(session: Session, like: str, now_ms: int, *, gone: bool = False) -> Answered:
    """Leave out every waiting unattributed file in the folder of the file ``like``."""
    path = session.scalar(select(FileRow.current_path).where(FileRow.public_id == like))
    if path is None:
        raise MagnetError("no such file")
    folder = _folder(path).casefold()
    files = [
        row.public_id
        for row in _rows(session, gone=gone)
        if row.outcome is AttributionOutcome.UNATTRIBUTED
        and _folder(row.current_path).casefold() == folder
    ]
    return answer(session, files, SKIP, ReviewVia.INBOX, now_ms)
