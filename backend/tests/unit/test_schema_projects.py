"""M2.0a: project registry tables and their constraints."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import Engine, func, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from magnet.database import migrate
from magnet.database.engine import create_db_engine
from magnet.database.models import (
    AliasKind,
    AliasSource,
    ProjectAliasRow,
    ProjectPathRow,
    ProjectRow,
)

TABLES = {"projects", "project_paths", "project_aliases"}


def project(s: Session, name: str = "Magnet") -> ProjectRow:
    row = ProjectRow(name=name, created_at=1, updated_at=1)
    s.add(row)
    s.flush()
    return row


def alias(p: ProjectRow, value: str, kind: AliasKind = AliasKind.NAME) -> ProjectAliasRow:
    return ProjectAliasRow(project_id=p.id, kind=kind, value=value, source=AliasSource.USER)


def test_upgrade_keeps_data_and_downgrade_removes_only_registry(tmp_path: Path) -> None:
    db = tmp_path / "m.db"
    migrate.upgrade(db)
    migrate.downgrade(db, "0004")
    eng = create_db_engine(db)
    try:
        assert set(inspect(eng).get_table_names()).isdisjoint(TABLES)
        with eng.begin() as c:
            c.execute(text("INSERT INTO context_log (ts, event) VALUES (7, 'foreground')"))
        migrate.upgrade(db)
        assert set(inspect(eng).get_table_names()) >= TABLES
        with eng.connect() as c:
            assert c.execute(text("SELECT ts FROM context_log")).scalars().all() == [7]
    finally:
        eng.dispose()


def test_project_without_folder_and_defaults(engine: Engine) -> None:
    with Session(engine) as s:
        p = project(s, "Étude client")
        s.commit()
        assert p.archived is False and p.stage is None and len(p.public_id) >= 20


def test_folder_belongs_to_one_project_ignoring_case(engine: Engine) -> None:
    with Session(engine) as s:
        a, b = project(s, "a"), project(s, "b")
        s.add(ProjectPathRow(project_id=a.id, path=r"C:\Desktop\École"))
        s.flush()
        s.add(ProjectPathRow(project_id=b.id, path=r"c:\desktop\ÉCOLE"))
        with pytest.raises(IntegrityError):
            s.flush()


def test_key_follows_an_edited_path(engine: Engine) -> None:
    with Session(engine) as s:
        row = ProjectPathRow(project_id=project(s).id, path=r"C:\Old")
        s.add(row)
        s.flush()
        row.path = r"C:\New"
        s.commit()
        assert row.path_key == r"c:\new"


def test_several_paths_but_one_primary(engine: Engine) -> None:
    with Session(engine) as s:
        p, other = project(s), project(s, "other")
        s.add(ProjectPathRow(project_id=p.id, path="C:/1", is_primary=True))
        s.add(ProjectPathRow(project_id=p.id, path="C:/2"))
        s.add(ProjectPathRow(project_id=p.id, path="C:/3"))
        s.add(ProjectPathRow(project_id=other.id, path="C:/4", is_primary=True))
        s.flush()
        s.add(ProjectPathRow(project_id=p.id, path="C:/5", is_primary=True))
        with pytest.raises(IntegrityError):
            s.flush()


def test_alias_shared_between_projects_but_not_repeated(engine: Engine) -> None:
    with Session(engine) as s:
        a, b = project(s, "a"), project(s, "b")
        s.add_all([alias(a, "STM"), alias(b, "stm"), alias(a, "STM", AliasKind.ABBREVIATION)])
        s.flush()
        s.add(alias(a, "stm"))
        with pytest.raises(IntegrityError):
            s.flush()


def test_paths_and_aliases_go_with_their_project(engine: Engine) -> None:
    with Session(engine) as s:
        p = project(s)
        s.add_all([ProjectPathRow(project_id=p.id, path="C:/1"), alias(p, "x")])
        s.flush()
        s.execute(text("DELETE FROM projects"))
        for model in (ProjectPathRow, ProjectAliasRow):
            assert s.scalar(select(func.count()).select_from(model)) == 0


def test_unknown_project_and_alias_kind_refused(engine: Engine) -> None:
    with pytest.raises(IntegrityError), Session(engine) as s:
        s.add(ProjectPathRow(project_id=99, path="C:/1"))
        s.flush()
    with pytest.raises(IntegrityError), engine.begin() as c:
        c.execute(text("INSERT INTO projects VALUES (1,'p','n',null,null,null,1,1,null,0)"))
        c.execute(text("INSERT INTO project_aliases VALUES (1,1,'bogus','v','v','user')"))
