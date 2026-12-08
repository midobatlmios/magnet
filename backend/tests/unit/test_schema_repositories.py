"""M3.1: repositories and project roots."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from sqlalchemy import Engine, func, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from magnet.cli import main
from magnet.database import migrate
from magnet.database.engine import create_db_engine
from magnet.database.models import ProjectRootRow, ProjectRow, RepositoryRow

TABLES = {"repositories", "project_roots"}


def project(s: Session, name: str = "Magnet") -> int:
    row = ProjectRow(name=name, created_at=1, updated_at=1)
    s.add(row)
    s.flush()
    return row.id


def test_upgrade_keeps_projects_and_downgrade_removes_only_these(migrated_db: Path) -> None:
    migrate.downgrade(migrated_db, "0005")
    eng = create_db_engine(migrated_db)
    try:
        assert set(inspect(eng).get_table_names()).isdisjoint(TABLES)
        with Session(eng) as s, s.begin():
            project(s, "kept")
        migrate.upgrade(migrated_db)
        assert set(inspect(eng).get_table_names()) >= TABLES
        with Session(eng) as s:
            assert s.scalars(select(ProjectRow.name)).all() == ["kept"]
    finally:
        eng.dispose()


def test_project_has_several_repositories(engine: Engine) -> None:
    with Session(engine) as s:
        p = project(s)
        s.add(RepositoryRow(project_id=p, path="C:\\p", remote_url="https://github.com/a/b"))
        s.add(RepositoryRow(project_id=p, path="C:\\p\\libs\\x", is_submodule=True))
        s.commit()
        first, second = s.scalars(select(RepositoryRow).order_by(RepositoryRow.id))
        assert not first.is_submodule and second.is_submodule and second.remote_url is None


def test_repository_belongs_to_one_project_ignoring_case(engine: Engine) -> None:
    with Session(engine) as s:
        a, b = project(s, "a"), project(s, "b")
        s.add(RepositoryRow(project_id=a, path="C:\\Desktop\\École"))
        s.flush()
        s.add(RepositoryRow(project_id=b, path="c:\\desktop\\ÉCOLE"))
        with pytest.raises(IntegrityError):
            s.flush()


def test_repositories_go_with_their_project(engine: Engine) -> None:
    with Session(engine) as s:
        s.add(RepositoryRow(project_id=project(s), path="C:\\p"))
        s.flush()
        s.execute(text("DELETE FROM projects"))
        assert s.scalar(select(func.count()).select_from(RepositoryRow)) == 0
        s.add(RepositoryRow(project_id=99, path="C:\\q"))
        with pytest.raises(IntegrityError):
            s.flush()


def test_root_defaults_and_rules(engine: Engine) -> None:
    with engine.begin() as c:  # defaults of the database itself
        c.execute(
            text("INSERT INTO project_roots (path, path_key, created_at) VALUES ('C:/A','c:/a',1)")
        )
    with Session(engine) as s:
        root = s.scalars(select(ProjectRootRow)).one()
        assert root.enabled is True and root.scan_depth == 4
    for wrong in (
        ProjectRootRow(path="c:/A", created_at=1),  # the same folder
        ProjectRootRow(path="C:/B", created_at=1, scan_depth=0),
    ):
        with pytest.raises(IntegrityError), Session(engine) as s:
            s.add(wrong)
            s.flush()


def test_project_list_works_before_the_engine_has_updated_the_database(
    isolated_env: Path,
) -> None:
    """The running engine migrates at its next start; listing must not wait for that."""
    db = isolated_env / "Magnet" / "magnet.db"
    migrate.upgrade(db, "0005")
    out, err = io.StringIO(), io.StringIO()
    assert main(["project", "list"], out, err) == 0, err.getvalue()
    migrate.downgrade(db, "0004")
    assert main(["project", "list"], out, err) == 1 and "needs an update" in err.getvalue()
