"""Where to look for projects, and which folders to leave out (spec §5.1, M3.4).

An ignored folder is only left out of the search for projects. It is still recorded like
any other; keeping a folder out of the recordings is a privacy exclusion.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from magnet.core.errors import MagnetError
from magnet.database.models import ProjectRootRow, SettingRow

ROOTS_REVISION = "0006"
IGNORED_KEY = "discovery.ignored_folders"


@dataclass(frozen=True, slots=True)
class Root:
    path: str
    scan_depth: int


def roots(session: Session) -> list[Root]:
    query = select(ProjectRootRow).where(ProjectRootRow.enabled).order_by(ProjectRootRow.id)
    return [Root(r.path, r.scan_depth) for r in session.scalars(query)]


def _root(session: Session, path: str) -> ProjectRootRow | None:
    query = select(ProjectRootRow).where(ProjectRootRow.path_key == path.casefold())
    return session.scalars(query).first()


def add_root(session: Session, path: str, depth: int, now_ms: int) -> None:
    """Adding a known one changes its depth."""
    row = _root(session, path)
    if row is None:
        session.add(ProjectRootRow(path=path, scan_depth=depth, created_at=now_ms))
    else:
        row.scan_depth, row.enabled = depth, True


def remove_root(session: Session, path: str) -> None:
    row = _root(session, path)
    if row is None:
        raise MagnetError(f"{path} is not a search folder")
    session.delete(row)


def ignored(session: Session) -> list[str]:
    row = session.get(SettingRow, IGNORED_KEY)
    return [] if row is None else [str(p) for p in json.loads(row.value_json)]


def set_ignored(session: Session, path: str, ignore: bool) -> None:
    paths = ignored(session)
    others = [p for p in paths if p.casefold() != path.casefold()]
    if not ignore and len(others) == len(paths):
        raise MagnetError(f"{path} is not ignored")
    new = sorted([*others, path] if ignore else others, key=str.casefold)
    session.merge(SettingRow(key=IGNORED_KEY, value_json=json.dumps(new, ensure_ascii=False)))
