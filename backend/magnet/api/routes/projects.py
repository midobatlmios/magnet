"""The projects (spec §8.4): the list, and one project with its history, files and folders."""

from __future__ import annotations

from dataclasses import dataclass
from itertools import groupby

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException

from magnet.api.web import Form, Web
from magnet.core.clock import ms_to_datetime
from magnet.core.errors import MagnetError
from magnet.core.logging import get_logger
from magnet.database.models import FileRow, ProjectRow, RepositoryRow
from magnet.engine.overview import names, projects
from magnet.projects import folders, registry, repositories
from magnet.projects.merge import merged
from magnet.projects.registry import ProjectChange
from magnet.search.history import Entry, history
from magnet.search.query import FoundFile, details, in_projects, project_folders, project_names

log = get_logger(__name__)

DAY_MS = 24 * 60 * 60_000
PERIODS = (7, 30, 90, 365)
FILES = 15
LINKS = 30  # files named under one entry


@dataclass(frozen=True, slots=True)
class Line:
    entry: Entry
    links: tuple[tuple[str, str], ...]  # public id and name of its files


def router(web: Web) -> APIRouter:
    r = APIRouter()
    services = web.services

    def find(session: Session, public_id: str) -> ProjectRow:
        query = select(ProjectRow).where(ProjectRow.public_id == public_id)
        row = session.scalars(query).first()
        if row is None:
            raise HTTPException(404)
        return row

    @r.get("/projects")
    def page(request: Request) -> HTMLResponse:
        with services.read() as session:
            found = projects(session, services.clock.now_ms(), archived=True)
        return web.page(request, "projects.html", projects=found)

    @r.get("/projects/{public_id}")
    def project(request: Request, public_id: str) -> Response:
        asked = request.query_params.get("days", "")
        days = int(asked) if asked.isdecimal() and int(asked) in PERIODS else PERIODS[0]
        now = services.clock.now_ms()
        with services.read() as session:
            row = find(session, public_id)
            into = merged(session).get(row.id)
            if into is not None:
                target = session.get_one(ProjectRow, into).public_id
                return web.done(request, f"/projects/{target}")
            told = history(session, row.id, now - days * DAY_MS, now + 1)
            return web.page(
                request,
                "project.html",
                project=registry.view(session, row),
                here=f"/projects/{public_id}",
                last=told.last_activity,
                days=_by_day(session, told.entries),
                period=days,
                periods=PERIODS,
                files=_newest(session, row.id),
                repositories=session.scalars(
                    select(RepositoryRow)
                    .where(RepositoryRow.project_id == row.id)
                    .order_by(RepositoryRow.path_key)
                ).all(),
            )

    def look_at_repositories(project_id: int) -> None:
        """Which Git repositories its folders hold now. The project itself is saved."""
        try:
            with services.read() as session:
                known = registry.list_projects(session, archived=True)
            registered = {path: p.id for p in known for path in p.paths}
            found, _ = repositories.scan(registered, [project_id])
            services.write(lambda s: repositories.store(s, found))
        except Exception:
            log.exception("repositories not read")

    @r.post("/projects")
    def add(request: Request) -> Response:
        form = Form(request)
        kind = registry.PLACE if form.text("type") == registry.PLACE else None
        change = ProjectChange(name=form.text("name"), type=kind)
        try:
            if form.text("folder"):
                watched = folders.watched(services.settings)
                change.add_paths = [folders.new_folder(form.text("folder"), watched)]
            now = services.clock.now_ms()
            name = change.name
            project_id = services.write(lambda s: registry.add(s, change, now))
        except MagnetError as exc:
            return web.problem(request, "/projects", exc)
        look_at_repositories(project_id)
        with services.read() as session:
            public_id = session.get_one(ProjectRow, project_id).public_id
        return web.done(request, f"/projects/{public_id}", f"{name} is added.")

    @r.post("/projects/{public_id}")
    def edit(request: Request, public_id: str) -> Response:
        form = Form(request)

        def work() -> str:
            with services.read() as session:
                row = find(session, public_id)
                project_id, name = row.id, row.name
            change = _change(form, folders.watched(services.settings))
            now = services.clock.now_ms()
            services.write(lambda s: registry.edit(s, name, change, now))
            if change.add_paths or change.remove_paths:
                look_at_repositories(project_id)
            return "Saved."

        return web.attempt(request, f"/projects/{public_id}", work)

    return r


def _change(form: Form, watched: list[str]) -> ProjectChange:
    change = ProjectChange()
    if form.has("name"):
        change.name = form.text("name")
        change.type = registry.PLACE if form.has("place") else form.text("type")
        change.stage = form.text("stage")
        change.description = form.text("description")
        change.archived = form.has("archived")
    if form.has("add_folder"):
        change.add_paths = [folders.new_folder(form.text("add_folder"), watched)]
    change.remove_paths = form.all("remove_folder")
    change.primary = form.text("main_folder") or None
    change.add_aliases = form.all("add_alias")
    change.remove_aliases = form.all("remove_alias")
    if change == ProjectChange():
        raise MagnetError("nothing to change")
    return change


def _by_day(session: Session, entries: tuple[Entry, ...]) -> list[tuple[int, list[Line]]]:
    """The newest day first, and the newest entry first in it."""
    public = names(session, {i for e in entries for i in e.file_ids[:LINKS]})
    lines = [
        Line(e, tuple((public[i], n) for i, n in zip(e.file_ids[:LINKS], e.names, strict=False)))
        for e in reversed(entries)
    ]
    days = groupby(lines, key=lambda x: ms_to_datetime(x.entry.start).astimezone().date())
    return [(found[0].entry.start, found) for found in (list(g) for _, g in days)]


def _newest(session: Session, project_id: int) -> tuple[FoundFile, ...]:
    gone = merged(session)
    ids = {project_id} | {old for old, into in gone.items() if into == project_id}
    inside = project_folders(session)
    found = session.scalars(
        select(FileRow.id)
        .where(in_projects(ids, inside), FileRow.baseline.is_(False))
        .order_by(FileRow.first_seen_at.desc(), FileRow.id.desc())
        .limit(FILES)
    ).all()
    return details(session, list(found), inside, project_names(session, gone))
