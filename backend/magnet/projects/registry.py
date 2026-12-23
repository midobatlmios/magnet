"""The project registry: add, edit, list (spec §5.1; basic version, M2.0b).

``add`` and ``edit`` run inside one write command (a transaction): either the whole
change is stored or nothing. They take plain data, so the same request works directly
or through the running engine (``engine/commands.py``). Folder paths arrive already
absolute; checks that need the disk or Windows live in ``projects/cli.py``.

Every change of folders also refreshes ``files.in_project_path``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from magnet.core.errors import MagnetError
from magnet.database.models import (
    AliasKind,
    AliasSource,
    ProjectAliasRow,
    ProjectPathRow,
    ProjectRow,
)
from magnet.database.repositories.files import refresh_in_project_path
from magnet.projects.git import clean_remote
from magnet.projects.merge import merged

TEXT_FIELDS = ("type", "stage", "description")
MAX_SHORT = 40  # type and stage columns
PLACE = "place"  # the type of a place: where files go that belong to no project (D52)


def is_place(type_: str | None) -> bool:
    return (type_ or "").casefold() == PLACE


class ProjectError(MagnetError):
    """The request cannot be applied (unknown project, name or folder already used …)."""


@dataclass(slots=True)
class ProjectChange:
    """What to set (None = leave as it is; an empty text clears the field)."""

    name: str | None = None
    type: str | None = None
    stage: str | None = None
    description: str | None = None
    archived: bool | None = None
    add_paths: list[tuple[str, int | None]] = field(default_factory=list)  # path, volume serial
    remove_paths: list[str] = field(default_factory=list)
    primary: str | None = None
    add_aliases: list[str] = field(default_factory=list)
    remove_aliases: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class ProjectView:
    id: int
    name: str
    type: str | None
    stage: str | None
    description: str | None
    archived: bool
    paths: list[str]  # primary first
    aliases: list[tuple[str, str]]  # kind, value

    @property
    def place(self) -> bool:
        return is_place(self.type)


_DOMAIN = re.compile(r"(?:[\w-]+\.)+[a-z]{2,}", re.IGNORECASE)
_ABBREVIATION = re.compile(r"[A-Z][A-Z0-9]{1,5}")


def parse_alias(text: str) -> tuple[AliasKind, str]:
    """``domain:example.com`` → explicit kind; otherwise guessed from how it looks."""
    text = text.strip()
    prefix, _, rest = text.partition(":")
    if prefix in {k.value for k in AliasKind} and rest.strip():
        return AliasKind(prefix), rest.strip()
    if not text:
        raise ProjectError("an alias cannot be empty")
    host, slash, _ = text.partition("/")
    if "://" in text or text.startswith("git@") or (slash and _DOMAIN.fullmatch(host)):
        return AliasKind.REMOTE_URL, text
    if _DOMAIN.fullmatch(text):
        return AliasKind.DOMAIN, text
    if _ABBREVIATION.fullmatch(text):
        return AliasKind.ABBREVIATION, text
    return AliasKind.NAME, text


# ------------------------------------------------------------------ writes


def add(session: Session, change: ProjectChange, now_ms: int) -> int:
    if change.name is None:
        raise ProjectError("a project needs a name")
    row = ProjectRow(name=_free_name(session, change.name), created_at=now_ms, updated_at=now_ms)
    session.add(row)
    session.flush()
    change.name = None  # done; the rest is an edit
    _apply(session, row, change)
    return row.id


def edit(session: Session, ref: str, change: ProjectChange, now_ms: int) -> int:
    row = find(session, ref)
    _apply(session, row, change)
    row.updated_at = now_ms
    session.flush()
    return row.id


def find(session: Session, ref: str) -> ProjectRow:
    """By name (any case), else by number as shown in ``project list``."""
    gone = merged(session)
    # merged projects last, so that a new project may have the name of one
    rows = sorted(session.scalars(select(ProjectRow)), key=lambda r: r.id in gone)
    row = _match(rows, ref)
    if row.id in gone:
        into = session.get_one(ProjectRow, gone[row.id])
        raise ProjectError(f"{row.name!r} was merged into {into.name!r}")
    return row


def _match(rows: list[ProjectRow], ref: str) -> ProjectRow:
    key = ref.strip().casefold()
    for row in rows:
        if row.name.casefold() == key:
            return row
    for row in rows:
        if str(row.id) == key:
            return row
    raise ProjectError(f"no project named {ref!r} (see: magnet project list)")


def _free_name(session: Session, name: str, own_id: int | None = None) -> str:
    name = name.strip()
    if not name:
        raise ProjectError("a project name cannot be empty")
    gone = merged(session)
    for row in session.scalars(select(ProjectRow)):
        if row.id != own_id and row.id not in gone and row.name.casefold() == name.casefold():
            state = " (archived)" if row.archived else ""
            raise ProjectError(f"there is already a project named {row.name!r}{state}")
    return name


def _apply(session: Session, row: ProjectRow, c: ProjectChange) -> None:
    if c.name is not None:
        row.name = _free_name(session, c.name, row.id)
    for attr in TEXT_FIELDS:
        value = getattr(c, attr)
        if value is None:
            continue
        value = value.strip()
        if attr != "description" and len(value) > MAX_SHORT:
            raise ProjectError(f"{attr} is too long (at most {MAX_SHORT} characters)")
        setattr(row, attr, value or None)
    if c.archived is not None:
        row.archived = c.archived
    for text in c.remove_aliases:
        _remove_alias(session, row, text)
    for text in c.add_aliases:
        _add_alias(session, row, text)
    if c.add_paths or c.remove_paths or c.primary is not None:
        _apply_paths(session, row, c)
        refresh_in_project_path(session)
    session.flush()


def _paths(session: Session, project_id: int) -> list[ProjectPathRow]:
    query = select(ProjectPathRow).where(ProjectPathRow.project_id == project_id)
    return list(session.scalars(query.order_by(ProjectPathRow.id)))


def _own_path(session: Session, row: ProjectRow, path: str) -> ProjectPathRow:
    for p in _paths(session, row.id):
        if p.path_key == path.casefold():
            return p
    raise ProjectError(f"{path} is not a folder of {row.name!r}")


def _apply_paths(session: Session, row: ProjectRow, c: ProjectChange) -> None:
    for path in c.remove_paths:
        session.delete(_own_path(session, row, path))
        session.flush()
    for path, serial in c.add_paths:
        taken = session.scalars(
            select(ProjectPathRow).where(ProjectPathRow.path_key == path.casefold())
        ).first()
        if taken is not None:
            owner = session.get_one(ProjectRow, taken.project_id)
            raise ProjectError(f"{path} already belongs to {owner.name!r}")
        session.add(ProjectPathRow(project_id=row.id, path=path, volume_serial=serial))
        session.flush()
    paths = _paths(session, row.id)
    if c.primary is not None:
        wanted: ProjectPathRow | None = _own_path(session, row, c.primary)
    else:  # keep the current one, else the oldest
        wanted = next((p for p in paths if p.is_primary), paths[0] if paths else None)
    for p in paths:
        if p is not wanted:
            p.is_primary = False
    session.flush()  # before setting the new one: only one primary at any moment
    if wanted is not None:
        wanted.is_primary = True


def _find_alias(
    session: Session, row: ProjectRow, kind: AliasKind, value: str
) -> ProjectAliasRow | None:
    return session.scalars(
        select(ProjectAliasRow).where(
            ProjectAliasRow.project_id == row.id,
            ProjectAliasRow.kind == kind,
            ProjectAliasRow.value_key == value.casefold(),
        )
    ).first()


def _alias(text: str) -> tuple[AliasKind, str]:
    """Repository addresses in one form, and never with a password or token in them."""
    kind, value = parse_alias(text)
    if kind is AliasKind.REMOTE_URL:
        cleaned = clean_remote(value)
        if cleaned is None and "://" not in value:
            cleaned = clean_remote(f"https://{value}")  # typed as github.com/me/app
        if cleaned is None and "@" in value:
            raise ProjectError("this is not the address of a repository")
        value = cleaned or value
    return kind, value


def _add_alias(session: Session, row: ProjectRow, text: str) -> None:
    kind, value = _alias(text)
    known = _find_alias(session, row, kind, value)
    if known is not None:  # adding it twice is harmless
        known.source = AliasSource.USER  # now it stays even if the repository moves
    else:
        session.add(
            ProjectAliasRow(project_id=row.id, kind=kind, value=value, source=AliasSource.USER)
        )
        session.flush()


def _remove_alias(session: Session, row: ProjectRow, text: str) -> None:
    kind, value = _alias(text)
    found = _find_alias(session, row, kind, value)
    if found is None:
        raise ProjectError(f"{row.name!r} has no alias {text!r}")
    session.delete(found)
    session.flush()


# ------------------------------------------------------------------ reads


def list_projects(session: Session, *, archived: bool = False) -> list[ProjectView]:
    query = select(ProjectRow)
    if not archived:
        query = query.where(ProjectRow.archived.is_(False))
    gone = merged(session)
    out = [view(session, row) for row in session.scalars(query) if row.id not in gone]
    return sorted(out, key=lambda v: (v.archived, v.name.casefold()))


def view(session: Session, row: ProjectRow) -> ProjectView:
    aliases = session.scalars(
        select(ProjectAliasRow)
        .where(ProjectAliasRow.project_id == row.id)
        .order_by(ProjectAliasRow.id)
    )
    return ProjectView(
        id=row.id,
        name=row.name,
        type=row.type,
        stage=row.stage,
        description=row.description,
        archived=row.archived,
        paths=[p.path for p in sorted(_paths(session, row.id), key=lambda p: not p.is_primary)],
        aliases=[(a.kind.value, a.value) for a in aliases],
    )
