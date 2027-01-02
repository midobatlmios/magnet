"""Running a search on the database (spec §7, roadmap M4.4, D42).

``search`` reads the query (``search/parser.py``) and ``find`` runs it: the newest files
that fit, how many fit in all, and which projects the project names stand for.

- Filters of one kind mean "or" (PDFs and images), different kinds mean "and".
- Every word must be somewhere in the names, the window title or the domains, or in the
  text of the file, where Magnet may read it (M7.7, D72). Files that fit without their text
  come first. Text that was read before the file changed does not count.
- The project of a file is what the user said, else what Magnet decided, else the project
  whose folder it is in now.
- A file that was there before Magnet (D17) has no known arrival: the day it was created
  is used, not the day Magnet first ran.

Only reads. It works on a file whose index row is not written yet, except for its words,
its app and its domains.
"""

from __future__ import annotations

import json
import unicodedata
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, tzinfo
from functools import partial
from pathlib import Path, PureWindowsPath
from typing import Any

from sqlalchemy import (
    ColumnElement,
    Row,
    Select,
    and_,
    case,
    column,
    false,
    func,
    literal_column,
    not_,
    or_,
    select,
    table,
    tuple_,
    union_all,
)
from sqlalchemy.orm import Session, aliased

from magnet.attribution import explanations
from magnet.attribution.families import SAME_SITE
from magnet.database.models import (
    SEARCH_FTS,
    AttributionOutcome,
    AttributionRow,
    FileOriginRow,
    FileRow,
    FileSearchRow,
    FileStatus,
    OriginSource,
    ProjectAliasRow,
    ProjectPathRow,
    ProjectRow,
    ReviewRow,
    ReviewVerdict,
)
from magnet.projects.merge import merged
from magnet.search.parser import (
    APPS,
    SCREENSHOT,
    AppFilter,
    DateFilter,
    DomainFilter,
    DownloadFilter,
    Filter,
    ParsedQuery,
    ProjectFilter,
    TypeFilter,
    parse,
)
from magnet.text import finding

LIMIT = 50
_TRIGRAM = 3  # the index finds nothing shorter
_INTERNET = 3  # Windows zone: 3 is the internet, 4 a restricted site


@dataclass(frozen=True, slots=True)
class FoundFile:
    id: int
    public_id: str
    name: str
    type: str | None  # as in ``TypeFilter``
    path: str  # where it is, or was last seen
    status: FileStatus
    arrived_at: int  # the day it was created, if ``baseline``
    baseline: bool  # it was there before Magnet
    project: str | None
    outcome: AttributionOutcome | None  # None: never decided
    score: float | None
    reviewed: bool  # the user said which project, or that there is none
    app: str | None  # in front at arrival, as is the title
    title: str | None
    domains: tuple[str, ...]
    downloaded: bool  # it came from the internet, even if from no known website
    explanation: str | None
    # Probably the same file (M6.3). They are given without links of their own.
    moved_to: FoundFile | None = None  # where it is now, on another drive
    moved_from: FoundFile | None = None  # what it was before


@dataclass(frozen=True, slots=True)
class SearchResult:
    query: ParsedQuery
    projects: Mapping[str, tuple[str, ...]]  # name as typed → projects; () if there is none
    total: int
    files: tuple[FoundFile, ...]  # newest first, at most the limit; last those by their text
    by_text: int = 0  # how many of ``total`` fit only with the text in them
    pieces: Mapping[str, tuple[finding.Part, ...]] = field(default_factory=dict)  # of those
    with_text: bool = False  # there is text that was searched
    text_busy: bool = False  # there is, but it could not be searched now


Condition = ColumnElement[bool]

# ------------------------------------------------------------------ what a file is

_ARRIVED = case(
    (FileRow.baseline, func.coalesce(FileRow.fs_created_at, FileRow.first_seen_at)),
    else_=FileRow.first_seen_at,
)

# The newest review of a decision, if any. Most have none, and then nothing is compared.
_newer = aliased(ReviewRow)
_NEWEST_REVIEW = and_(
    ReviewRow.attribution_id == AttributionRow.id,
    not_(
        select(_newer.id)
        .where(
            _newer.attribution_id == ReviewRow.attribution_id,
            tuple_(_newer.reviewed_at, _newer.id) > tuple_(ReviewRow.reviewed_at, ReviewRow.id),
        )
        .correlate(ReviewRow)
        .exists()
    ),
)
_REVIEWED = func.coalesce(
    ReviewRow.verdict.in_((ReviewVerdict.CORRECT, ReviewVerdict.INCORRECT)), false()
)
# Answered by the user or by Magnet; the folder a file is in only counts if not.
_ANSWERED = or_(_REVIEWED, AttributionRow.outcome == AttributionOutcome.AUTO)
# As it was decided: a merged project still counts for itself here (D29).
_ANSWER = case(
    (ReviewRow.verdict == ReviewVerdict.INCORRECT, ReviewRow.correct_project_id),
    else_=AttributionRow.project_id,
)


def _decided(condition: Condition) -> Select[int]:
    """Files whose current decision, with its newest review, fits the condition."""
    return (
        select(AttributionRow.file_id)
        .outerjoin(ReviewRow, _NEWEST_REVIEW)
        .where(AttributionRow.superseded_by.is_(None), condition)
    )


@dataclass(frozen=True, slots=True)
class Folder:
    project_id: int
    inside: str  # what every path in it starts with, in lower case


def project_folders(session: Session) -> list[Folder]:
    """The project folders, the deepest first: the first that holds a file is its own."""
    rows = session.execute(select(ProjectPathRow.project_id, ProjectPathRow.path_key))
    folders = [Folder(r.project_id, r.path_key.rstrip("\\") + "\\") for r in rows]
    return sorted(folders, key=lambda f: len(f.inside), reverse=True)


def _is_inside(folder: Folder) -> Condition:
    # "]" comes right after "\", so this is a range the index on paths can serve.
    return and_(FileRow.path_key >= folder.inside, FileRow.path_key < folder.inside[:-1] + "]")


def _in_folder_of(ids: Collection[int], folders: Iterable[Folder]) -> Condition:
    """In a folder of these projects, and not in a deeper one of another project."""
    others = [f for f in folders if f.project_id not in ids]
    return or_(
        false(),
        *(
            and_(
                _is_inside(own),
                *(not_(_is_inside(o)) for o in others if o.inside.startswith(own.inside)),
            )
            for own in folders
            if own.project_id in ids
        ),
    )


# ------------------------------------------------------------------ filters → conditions


def _having_origin(condition: Condition) -> Condition:
    return FileRow.id.in_(select(FileOriginRow.file_id).where(condition))


def _indexed(condition: Condition) -> Condition:
    return FileRow.id.in_(select(FileSearchRow.file_id).where(condition))


def of_type(name: str) -> Condition:
    if name == SCREENSHOT:
        return _having_origin(FileOriginRow.source == OriginSource.SCREENSHOT)
    return FileRow.file_type == name


def was_downloaded() -> Condition:
    return _having_origin(
        or_(
            FileOriginRow.source == OriginSource.BROWSER_HISTORY,
            FileOriginRow.zone_id >= _INTERNET,
        )
    )


def _domain(domain: str) -> Condition:
    """The website itself, a part of it (codeload.github.com for github.com), or another
    address its files come from (githubusercontent.com)."""
    lines = "\n" + FileSearchRow.domains + "\n"
    return _indexed(
        or_(
            *(
                and_(
                    func.instr(FileSearchRow.domains, site) > 0,  # quick: most rows stop here
                    or_(func.instr(lines, f"\n{site}\n") > 0, func.instr(lines, f".{site}\n") > 0),
                )
                for site in (domain, *SAME_SITE.get(domain, ()))
            )
        )
    )


def _dates(wanted: DateFilter, tz: tzinfo | None) -> Condition:
    start, end = wanted.period.bounds_ms(tz)
    return and_(start <= _ARRIVED, end > _ARRIVED)


def in_projects(ids: Collection[int], folders: list[Folder]) -> Condition:
    """Files of these projects. ``ids`` also has the projects merged into them."""
    # Three ways, each by its own index: decided for them, corrected to them, or nothing
    # said and in their folder.
    decided = _decided(and_(AttributionRow.project_id.in_(ids), _ANSWER.in_(ids)))
    corrected = _decided(and_(ReviewRow.correct_project_id.in_(ids), _ANSWER.in_(ids)))
    answered = _decided(_ANSWERED).where(AttributionRow.file_id == FileRow.id).correlate(FileRow)
    return or_(
        FileRow.id.in_(decided),
        FileRow.id.in_(corrected),
        and_(_in_folder_of(ids, folders), not_(answered.exists())),
    )


def _words(words: Iterable[str]) -> list[Condition]:
    conditions: list[Condition] = []
    phrases: list[str] = []
    for word in words:  # LIKE and the index both ignore the case
        text = unicodedata.normalize("NFC", word.replace("\0", ""))
        if sum(not unicodedata.combining(c) for c in text) >= _TRIGRAM:
            phrases.append('"' + text.replace('"', '""') + '"')
        elif text:
            columns = (FileSearchRow.names, FileSearchRow.title, FileSearchRow.domains)
            conditions.append(_indexed(or_(*(c.contains(text, autoescape=True) for c in columns))))
    if phrases:
        index = table(SEARCH_FTS, column("rowid"))
        matching = literal_column(SEARCH_FTS).op("MATCH")(" ".join(phrases))
        conditions.append(FileRow.id.in_(select(index.c.rowid).where(matching)))
    return conditions


def _condition(
    wanted: Filter, project_ids: Collection[int], folders: list[Folder], tz: tzinfo | None
) -> Condition:
    match wanted:
        case TypeFilter(type=name):
            return of_type(name)
        case DateFilter():
            return _dates(wanted, tz)
        case DownloadFilter():
            return was_downloaded()
        case DomainFilter(domain=domain):
            return _domain(domain)
        case AppFilter(processes=processes):
            return _indexed(FileSearchRow.app.in_(processes))
        case ProjectFilter():
            return in_projects(project_ids, folders)  # all the projects named, together


# ------------------------------------------------------------------ names


def known_apps(session: Session) -> dict[str, tuple[str, ...]]:
    """``APPS`` and the other apps that were in front when a file arrived, each by the
    name of its program."""
    listed = {process for processes in APPS.values() for process in processes}
    seen = session.scalars(
        select(FileSearchRow.app).where(FileSearchRow.app.is_not(None)).distinct()
    )
    others = {
        name: (app,)
        for app in seen
        if app and app not in listed and (name := app.removesuffix(".exe").strip())
    }
    return {**others, **APPS}


def known_projects(session: Session) -> list[str]:
    """The names and aliases of the registry."""
    names = session.scalars(select(ProjectRow.name)).all()
    return [*names, *session.scalars(select(ProjectAliasRow.value))]


def project_names(session: Session, gone: Mapping[int, int]) -> dict[int, str]:
    """A merged project has the name of the one it is part of now."""
    names = {r.id: r.name for r in session.execute(select(ProjectRow.id, ProjectRow.name))}
    return names | {old: names[into] for old, into in gone.items()}


def _projects_called(session: Session, name: str, gone: Mapping[int, int]) -> set[int]:
    """By name or alias. More than one if they share an alias."""
    key = name.casefold()
    named = {
        row.id
        for row in session.execute(select(ProjectRow.id, ProjectRow.name))
        if row.name.casefold() == key
    }
    alias = select(ProjectAliasRow.project_id).where(ProjectAliasRow.value_key == key)
    return (named | set(session.scalars(alias))) - gone.keys()


# ------------------------------------------------------------------ results


def _explanation(
    row: Row[*tuple[Any, ...]], project: str | None, names: Mapping[int, str]
) -> str | None:
    if row.reviewed:
        return "You said so." if project else "You said it belongs to no project."
    if not row.answered and project:
        return f"It is in the folder of {project}."
    if row.candidates_json is None:
        return None
    try:
        decision = explanations.from_json(row.candidates_json)
    except (ValueError, KeyError, TypeError):
        return None  # its text was replaced by retention (D34)
    return " ".join(explanations.explain(decision, names)[:2])


def _file(row: Row[*tuple[Any, ...]], folders: list[Folder], names: Mapping[int, str]) -> FoundFile:
    if row.answered:
        project_id = row.answer
    else:
        inside = (f.project_id for f in folders if row.path_key.startswith(f.inside))
        project_id = next(inside, None)
    project = names.get(project_id)
    return FoundFile(
        id=row.id,
        public_id=row.public_id,
        name=PureWindowsPath(row.current_path).name,
        type=SCREENSHOT if row.is_screenshot else row.file_type,
        path=row.current_path,
        status=row.status,
        arrived_at=row.arrived_at,
        baseline=row.baseline,
        project=project,
        outcome=row.outcome,
        score=row.score,
        reviewed=bool(row.reviewed),
        app=row.app,
        title=row.title,
        domains=tuple((row.domains or "").split()),
        downloaded=bool(row.downloaded),
        explanation=_explanation(row, project, names),
    )


def details(
    session: Session, ids: list[int], folders: list[Folder], names: Mapping[int, str]
) -> tuple[FoundFile, ...]:
    """These files, in this order, each with the one it probably was or became."""
    found = _details(session, ids, folders, names)
    all_links = session.execute(
        select(FileRow.id, FileRow.moved_to_id).where(FileRow.moved_to_id.is_not(None))
    )
    links = [(old, new) for old, new in all_links if new and (old in found or new in found)]
    if links:
        ends = {i for link in links for i in link}
        known = found | _details(session, ends - found.keys(), folders, names)
        for old, new in links:
            if old in found:
                found[old] = replace(found[old], moved_to=known[new])
            if new in found:
                found[new] = replace(found[new], moved_from=known[old])
    return tuple(found[i] for i in ids)


def _details(
    session: Session, ids: Collection[int], folders: list[Folder], names: Mapping[int, str]
) -> dict[int, FoundFile]:
    rows = session.execute(
        select(
            FileRow.id,
            FileRow.public_id,
            FileRow.current_path,
            FileRow.path_key,
            FileRow.file_type,
            FileRow.status,
            FileRow.baseline,
            _ARRIVED.label("arrived_at"),
            of_type(SCREENSHOT).label("is_screenshot"),
            was_downloaded().label("downloaded"),
            FileSearchRow.app,
            FileSearchRow.title,
            FileSearchRow.domains,
            AttributionRow.outcome,
            AttributionRow.score,
            AttributionRow.candidates_json,
            _REVIEWED.label("reviewed"),
            _ANSWERED.label("answered"),
            _ANSWER.label("answer"),
        )
        .select_from(FileRow)
        .outerjoin(FileSearchRow, FileSearchRow.file_id == FileRow.id)
        .outerjoin(
            AttributionRow,
            and_(AttributionRow.file_id == FileRow.id, AttributionRow.superseded_by.is_(None)),
        )
        .outerjoin(ReviewRow, _NEWEST_REVIEW)
        .where(FileRow.id.in_(ids))
    )
    return {row.id: _file(row, folders, names) for row in rows}


def _among(rows: str) -> Condition:
    """``rows``: a JSON list of row numbers, of any length."""
    return FileRow.id.in_(select(func.json_each(rows).table_valued("value").c.value))


def _facts(session: Session, ids: Collection[int]) -> dict[int, finding.FileFacts]:
    rows = session.execute(
        select(FileRow.id, FileRow.public_id, FileRow.size, FileRow.fs_modified_at).where(
            _among(json.dumps(list(ids)))
        )
    )
    return {r.id: finding.FileFacts(r.public_id, r.size, r.fs_modified_at) for r in rows}


def _by_text(
    hits: Sequence[str], words: Sequence[str], conditions: Iterable[Condition]
) -> Select[Any]:
    """The files that fit only with their text: each word is in it or in the names."""
    in_names = [(_among(rows), c) for w, rows in zip(words, hits, strict=True) for c in _words([w])]
    return select(
        FileRow.id, _ARRIVED.label("arrived_at"), literal_column("1").label("by_text")
    ).where(
        or_(*(text for text, _ in in_names)),
        *(or_(text, named) for text, named in in_names if len(in_names) > 1),
        not_(and_(*(named for _, named in in_names))),
        *conditions,
    )


def find(
    session: Session,
    query: ParsedQuery,
    *,
    statuses: Collection[FileStatus] = (),
    outcomes: Collection[AttributionOutcome] = (),
    limit: int = LIMIT,
    tz: tzinfo | None = None,
    text_db: Path | None = None,
    _out_of_date: Collection[int] = (),
    _all_compared: bool = False,
) -> SearchResult:
    """The files that fit the query. Without anything to look for: the newest files."""
    gone = merged(session)
    called = {
        f.name: _projects_called(session, f.name, gone)
        for f in query.filters
        if isinstance(f, ProjectFilter)
    }
    folders = project_folders(session)
    # Decisions keep the project they named, so one merged into it counts too (D29).
    project_ids = set().union(*called.values())
    project_ids |= {old for old, into in gone.items() if into in project_ids}
    by_kind: dict[type[Filter], list[Condition]] = {}
    for wanted in dict.fromkeys(query.filters):
        same_kind = by_kind.setdefault(type(wanted), [])
        if not (same_kind and isinstance(wanted, ProjectFilter)):
            same_kind.append(_condition(wanted, project_ids, folders, tz))
    conditions = [or_(*same_kind) for same_kind in by_kind.values()]
    if statuses:
        conditions.append(FileRow.status.in_(statuses))
    if outcomes:
        current = AttributionRow.superseded_by.is_(None)
        decided = select(AttributionRow.file_id).where(
            current, AttributionRow.outcome.in_(outcomes)
        )
        conditions.append(FileRow.id.in_(decided))
    # Found once, then counted and sorted: SQLite keeps what is used twice.
    hits: list[str] | None = None
    busy = False
    if text_db is not None and query.words:
        try:
            hits = finding.find(text_db, query.words)
        except finding.TextBusy:
            busy = True
    by_name = select(
        FileRow.id, _ARRIVED.label("arrived_at"), literal_column("0").label("by_text")
    ).where(*conditions, *_words(query.words))
    in_text = hits is not None and any(rows != "[]" for rows in hits)
    fits = (
        union_all(
            by_name,
            _by_text(
                hits or (),
                query.words,
                [*conditions, not_(_among(json.dumps(list(_out_of_date))))]
                if _out_of_date
                else conditions,
            ),
        )
        if in_text
        else by_name
    ).cte("fits")
    page = session.execute(
        select(
            fits.c.id,
            fits.c.by_text,
            select(func.count()).select_from(fits).scalar_subquery(),
            select(func.sum(fits.c.by_text)).scalar_subquery() if in_text else literal_column("0"),
        )
        .order_by(fits.c.by_text, fits.c.arrived_at.desc(), fits.c.id.desc())
        .limit(max(1, limit))
    ).all()
    ids = [row[0] for row in page]
    total, by_text = (page[0][2], page[0][3]) if page else (0, 0)
    pieces: dict[int, tuple[finding.Part, ...]] = {}
    only_text = [row[0] for row in page if row[1]]
    if only_text and text_db is not None:
        same = partial(find, session, query, statuses=statuses, outcomes=outcomes, limit=limit)
        try:
            pieces = finding.pieces(text_db, _facts(session, only_text), query.words)
            old = set(only_text) - pieces.keys()
            if old and total > len(page) and not _all_compared:
                # Files that changed and were not read again yet: fill the page with others.
                # Should there be more, compare all texts once, which takes longer.
                if _out_of_date:
                    texts = finding.facts(text_db)
                    now = _facts(session, texts.keys())
                    old = {row for row, facts in texts.items() if now.get(row) != facts}
                return same(
                    tz=tz, text_db=text_db, _out_of_date=old, _all_compared=bool(_out_of_date)
                )
        except finding.TextBusy:
            # Without a look at the texts nobody knows whether they are of these files.
            return replace(same(tz=tz), text_busy=True)
        just_changed = set(only_text) - pieces.keys()
        ids = [i for i in ids if i not in just_changed]
        total, by_text = total - len(just_changed), by_text - len(just_changed)
    names = project_names(session, gone)
    files = details(session, ids, folders, names)
    return SearchResult(
        query=query,
        projects={n: tuple(sorted(names[i] for i in found)) for n, found in called.items()},
        total=total,
        files=files,
        by_text=by_text,
        pieces={f.public_id: pieces[f.id] for f in files if f.id in pieces},
        with_text=hits is not None,
        text_busy=busy,
    )


def search(
    session: Session,
    text: str,
    today: date,
    *,
    statuses: Collection[FileStatus] = (),
    outcomes: Collection[AttributionOutcome] = (),
    limit: int = LIMIT,
    text_db: Path | None = None,
) -> SearchResult:
    """Read ``text`` and run it, with the days, the apps and the projects of this PC.
    ``text_db``: where the text of files is, if there is any."""
    query = parse(text, today, apps=known_apps(session), projects=known_projects(session))
    return find(session, query, statuses=statuses, outcomes=outcomes, limit=limit, text_db=text_db)
