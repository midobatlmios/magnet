"""``magnet project ...``: the registry on the command line.

add, list, edit (M2.0b), discover (M3.2), refresh (M3.3), root, ignore, merge (M3.4).
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Callable
from pathlib import Path, PureWindowsPath
from typing import Any, TextIO

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from magnet.core.clock import SystemClock
from magnet.core.config import Settings
from magnet.core.errors import DatabaseError, MagnetError
from magnet.database import migrate
from magnet.database.models import ProjectRow
from magnet.files.identity import get_identity
from magnet.projects import git, roots
from magnet.projects.discovery import DEFAULT_DEPTH, Proposal, Repository, discover
from magnet.projects.merge import MERGES_REVISION
from magnet.projects.registry import (
    ProjectChange,
    ProjectError,
    ProjectView,
    find,
    list_projects,
    view,
)
from magnet.projects.repositories import REPOSITORIES_REVISION, scan
from magnet.projects.roots import ROOTS_REVISION, Root

type Ask = Callable[[str], str]

REGISTRY_REVISION = "0005"  # first one with the project tables
ALIAS_HELP = (
    "another name, abbreviation, web domain or repository URL; the kind is guessed, "
    "or write it: name:, abbreviation:, domain:, remote_url:, token:"
)


def add_parser(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    project = commands.add_parser("project", help="register and edit your projects")
    actions = project.add_subparsers(dest="project_command", metavar="ACTION", required=True)

    add = actions.add_parser("add", help="register a project")
    add.add_argument("name")
    add.add_argument(
        "--path", action="append", default=[], metavar="FOLDER", help="repeatable; first = main"
    )
    add.add_argument("--alias", action="append", default=[], help=f"repeatable; {ALIAS_HELP}")
    _text_options(add)

    ls = actions.add_parser("list", help="show registered projects")
    ls.add_argument("--all", action="store_true", help="include archived projects")

    look = actions.add_parser("discover", help="look for projects that are not registered yet")
    look.add_argument("folder", nargs="?", help="default: the folders from 'project root'")
    _depth_option(look, None)
    look.add_argument("--ask", action="store_true", help="ask for each one: add, ignore or not now")

    root = actions.add_parser("root", help="folders in which 'discover' looks")
    root_actions = root.add_subparsers(dest="root_command", metavar="ACTION", required=True)
    root_add = root_actions.add_parser("add", help="also changes the depth of a known one")
    root_add.add_argument("folder")
    _depth_option(root_add, DEFAULT_DEPTH)
    root_actions.add_parser("remove").add_argument("folder")
    root_actions.add_parser("list")

    ignore = actions.add_parser(
        "ignore", help="never propose this folder (it is still recorded); without one: show them"
    )
    ignore.add_argument("folder", nargs="?")
    ignore.add_argument("--remove", action="store_true", help="propose it again")

    merge = actions.add_parser("merge", help="make a project part of another one")
    merge.add_argument("project", help="name or number of the one that goes")
    merge.add_argument("into", help="name or number of the one that stays")
    merge.add_argument("--yes", action="store_true", help="do it; without this only shows it")

    actions.add_parser("refresh", help="read the Git repositories of your projects again")

    edit = actions.add_parser("edit", help="change a project")
    edit.add_argument("project", help="name or number from 'project list'")
    edit.add_argument("--name", help="new name")
    edit.add_argument("--add-path", action="append", default=[], metavar="FOLDER")
    edit.add_argument("--remove-path", action="append", default=[], metavar="FOLDER")
    edit.add_argument("--primary", metavar="FOLDER", help="make this its main folder")
    edit.add_argument("--add-alias", action="append", default=[], metavar="ALIAS", help=ALIAS_HELP)
    edit.add_argument("--remove-alias", action="append", default=[], metavar="ALIAS")
    state = edit.add_mutually_exclusive_group()
    state.add_argument("--archive", dest="archived", action="store_true", default=None)
    state.add_argument("--unarchive", dest="archived", action="store_false", default=None)
    _text_options(edit)


def _depth_option(parser: argparse.ArgumentParser, default: int | None) -> None:
    parser.add_argument(
        "--depth",
        type=int,
        choices=range(1, 11),
        default=default,
        metavar="N",
        help=f"folder levels to look into, 1 to 10 (normally {DEFAULT_DEPTH})",
    )


def _text_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--type", help="free text, e.g. code, design, research")
    parser.add_argument("--stage", help="free text, e.g. Idea, Active, Paused, Shipped")
    parser.add_argument("--description")


def run(args: argparse.Namespace, settings: Settings, out: TextIO, ask: Ask = input) -> int:
    if args.project_command == "list":
        _list(settings, out, args.all)
        return 0

    if args.project_command == "discover":
        _discover(settings, out, args.folder, args.depth, ask if args.ask else None)
        return 0

    others = {"root": _run_root, "ignore": _run_ignore, "merge": _run_merge}
    if args.project_command in others:
        others[args.project_command](args, settings, out)
        return 0

    if args.project_command == "refresh":
        _refresh(settings, out, None)
        _list(settings, out, include_archived=False)
        return 0

    change = ProjectChange(
        name=args.name, type=args.type, stage=args.stage, description=args.description
    )
    if args.project_command == "add":
        change.add_paths = [_new_folder(p, settings) for p in args.path]
        change.add_aliases = args.alias
        _save(settings, out, "project_add", change)
    else:
        change.archived = args.archived
        change.add_paths = [_new_folder(p, settings) for p in args.add_path]
        change.remove_paths = [_absolute(p) for p in args.remove_path]
        change.primary = None if args.primary is None else _absolute(args.primary)
        change.add_aliases, change.remove_aliases = args.add_alias, args.remove_alias
        if change == ProjectChange():
            raise ProjectError("nothing to change (see: magnet project edit --help)")
        _save(settings, out, "project_edit", change, args.project)
    return 0


def _save(
    settings: Settings, out: TextIO, op: str, change: ProjectChange, ref: str | None = None
) -> None:
    from magnet.engine.commands import submit

    project_id = submit(settings, SystemClock(), op, change, ref)
    print("Project added:" if op == "project_add" else "Project updated:", file=out)
    if change.add_paths or change.remove_paths:
        try:
            _refresh(settings, out, project_id)
        except MagnetError as exc:  # the project itself is saved
            print(f"Git details not read: {exc}. Later: magnet project refresh", file=out)
    with _reader(settings) as session:
        _print(view(session, session.get_one(ProjectRow, project_id)), out)


# ------------------------------------------------------------------ folders


def _absolute(path: str) -> str:
    return os.path.abspath(path)  # noqa: PTH100 - also normalises; must not follow links


def _new_folder(text: str, settings: Settings) -> tuple[str, int | None]:
    path = _absolute(text)
    if not Path(path).is_dir():
        raise ProjectError(f"no such folder: {path}")
    inside = PureWindowsPath(path)
    for watched in _watched(settings):
        if PureWindowsPath(watched).is_relative_to(inside):
            # e.g. the whole Desktop: every loose file would belong to the project
            raise ProjectError(f"{path} contains the watched folder {watched}; use a subfolder")
    if inside.parent == inside:
        raise ProjectError(f"{path} is a whole drive; use a folder")
    identity = get_identity(path)
    return path, identity.volume_serial_for_db if identity else None


def _watched(settings: Settings) -> list[str]:
    if sys.platform != "win32":  # pragma: no cover
        return []
    from magnet.collectors.known_folders import resolve_watched_folders
    from magnet.collectors.win32 import Win32FolderApi

    folders = resolve_watched_folders(
        Win32FolderApi(), settings.watched_known_folders, settings.extra_watched_folders
    )
    return [str(f.path) for f in folders]


# ------------------------------------------------------------------ output


class _reader:
    """Read-only session: needs no lock, works while the engine records."""

    def __init__(self, settings: Settings) -> None:
        url = f"sqlite+pysqlite:///file:{settings.db_path.as_posix()}?mode=ro&uri=true"
        self._engine = create_engine(url)
        self._session = Session(self._engine)

    def __enter__(self) -> Session:
        return self._session

    def __exit__(self, *_exc: object) -> None:
        self._session.close()
        self._engine.dispose()


def _projects(settings: Settings, include_archived: bool) -> list[ProjectView]:
    if not settings.db_path.exists():
        return []
    if (migrate.current_revision(settings.db_path) or "") < REGISTRY_REVISION:
        raise DatabaseError("the database needs an update: restart the Magnet engine")
    with _reader(settings) as session:
        return list_projects(session, archived=include_archived)


def _refresh(settings: Settings, out: TextIO, only: int | None) -> None:
    from magnet.engine.commands import submit

    projects = _projects(settings, include_archived=True)
    registered = {path: p.id for p in projects for path in p.paths}
    wanted = [p for p in projects if (not p.archived if only is None else p.id == only)]
    found, unreadable = scan(registered, [p.id for p in wanted])
    for p in wanted:
        if p.id in unreadable:
            print(f"{p.name}: a folder cannot be read now, Git details left as they are", file=out)
    if found.projects:
        submit(
            settings,
            SystemClock(),
            "project_repositories",
            found,
            needs_revision=REPOSITORIES_REVISION,
        )


def _search_folder(text: str) -> str:
    path = _absolute(text)
    if not Path(path).is_dir():
        raise ProjectError(f"no such folder: {path}")
    if Path(path).parent == Path(path):
        raise ProjectError(f"{path} is a whole drive; use a folder")
    return path


def _roots(settings: Settings) -> list[Root]:
    if not settings.db_path.exists():
        return []
    if (migrate.current_revision(settings.db_path) or "") < ROOTS_REVISION:
        raise DatabaseError("the database needs an update: restart the Magnet engine")
    with _reader(settings) as session:
        return roots.roots(session)


def _ignored(settings: Settings) -> list[str]:
    if not settings.db_path.exists():
        return []
    with _reader(settings) as session:
        return roots.ignored(session)


def _discover(
    settings: Settings, out: TextIO, folder: str | None, depth: int | None, ask: Ask | None
) -> None:
    if folder is not None:
        search = [Root(_search_folder(folder), depth or DEFAULT_DEPTH)]
    else:
        search = [Root(r.path, depth or r.scan_depth) for r in _roots(settings)]
        if not search:
            raise ProjectError(
                "which folder? Name it, or save one for next time: magnet project root add FOLDER"
            )
    projects = {p.id: p for p in _projects(settings, include_archived=True)}
    registered = {path: p.id for p in projects.values() for path in p.paths}
    never = [*_watched(settings), *(r.path for r in search)]
    proposals: dict[str, Proposal] = {}  # two search folders may overlap
    repositories: dict[int, dict[str, Repository]] = {}
    unreadable: dict[str, None] = {}
    for r in search:
        found = discover(
            r.path, registered, depth=r.scan_depth, exclude=_ignored(settings), watched=never
        )
        for proposal in found.proposals:
            proposals.setdefault(proposal.path.casefold(), proposal)
        for project_id, inside in found.repositories.items():
            repositories.setdefault(project_id, {}).update({x.path: x for x in inside})
        unreadable |= dict.fromkeys(found.unreadable)

    for path in unreadable:
        print(f"Could not look into {path}", file=out)
    if not proposals:
        print("No new projects found.", file=out)
    for proposal in proposals.values():
        print(f"{proposal.name}  ({', '.join(proposal.markers)})", file=out)
        print(f"     folder  {proposal.path}", file=out)
        _print_nested(proposal.repositories, [proposal.path], out)
        if ask is not None and not _decide(settings, out, proposal, ask):
            return
    if ask is not None:
        return
    if proposals:
        print("\nNothing was registered. To choose: magnet project discover --ask", file=out)
    for project_id, known in repositories.items():
        if known:
            print(f"\nAlready registered: {projects[project_id].name}", file=out)
            _print_nested(list(known.values()), [], out)


def _decide(settings: Settings, out: TextIO, proposal: Proposal, ask: Ask) -> bool:
    """Ask what to do with one proposal. False = stop asking."""
    while True:
        try:
            answer = ask("a = add   i = always ignore   Enter = not now   q = stop > ")
            answer = answer.strip().casefold()
            if answer in ("", "q"):
                return answer == ""
            if answer == "i":
                _ignore(settings, proposal.path, ignore=True)
                print("Ignored. To undo: magnet project ignore --remove FOLDER", file=out)
                return True
            if answer == "a":
                name = ask(f"Name (Enter = {proposal.name}) > ").strip() or proposal.name
                change = ProjectChange(name=name, add_paths=[_new_folder(proposal.path, settings)])
                _save(settings, out, "project_add", change)
                return True
            print("Not one of the choices.", file=out)
        except (EOFError, KeyboardInterrupt):
            return False
        except MagnetError as exc:  # e.g. the name is taken
            print(f"Not done: {exc}", file=out)


def _ignore(settings: Settings, path: str, *, ignore: bool) -> None:
    from magnet.engine.commands import submit

    data = {"path": path, "ignore": ignore}
    submit(settings, SystemClock(), "project_ignore", data, needs_revision=MERGES_REVISION)


def _run_ignore(args: argparse.Namespace, settings: Settings, out: TextIO) -> None:
    if args.folder is not None:
        _ignore(settings, _absolute(args.folder), ignore=not args.remove)
    elif args.remove:
        raise ProjectError("which folder?")
    paths = _ignored(settings)
    print("Ignored when looking for projects:" if paths else "No ignored folders.", file=out)
    for path in paths:
        print(f"     {path}", file=out)


def _run_root(args: argparse.Namespace, settings: Settings, out: TextIO) -> None:
    from magnet.engine.commands import submit

    if args.root_command == "add":
        data: dict[str, Any] = {"path": _search_folder(args.folder), "depth": args.depth}
        op = "project_root_add"
    elif args.root_command == "remove":
        data, op = {"path": _absolute(args.folder)}, "project_root_remove"
    if args.root_command != "list":
        submit(settings, SystemClock(), op, data, needs_revision=MERGES_REVISION)
    found = _roots(settings)
    print("Looking for projects in:" if found else "No search folders.", file=out)
    for r in found:
        print(f"     {r.path}  ({r.scan_depth} levels)", file=out)


def _run_merge(args: argparse.Namespace, settings: Settings, out: TextIO) -> None:
    from magnet.engine.commands import submit

    _projects(settings, include_archived=True)  # refuses a database that is too old
    if not settings.db_path.exists():
        raise ProjectError("no projects yet")
    with _reader(settings) as session:
        source, into = (view(session, find(session, x)) for x in (args.project, args.into))
    if source.id == into.id:
        raise ProjectError("a project cannot be merged into itself")
    if not args.yes:
        _print(source, out)
        print(
            f"\nAll of this, and its labelled files, would become part of {into.name!r}. This "
            "cannot be undone.\nNothing was changed. To do it, add --yes",
            file=out,
        )
        return
    data = {"source": source.id, "into": into.id}
    submit(settings, SystemClock(), "project_merge", data, needs_revision=MERGES_REVISION)
    print(f"{source.name!r} is now part of:", file=out)
    with _reader(settings) as session:
        _print(view(session, session.get_one(ProjectRow, into.id)), out)


def _print_nested(repositories: list[Repository], known: list[str], out: TextIO) -> None:
    for r in repositories:
        if r.path not in known:
            print(f"     git     {r.path}" + ("  (submodule)" if r.is_submodule else ""), file=out)
        remote = git.read(r.path).remote_url
        if remote:
            print(f"     address {remote}", file=out)


def _list(settings: Settings, out: TextIO, include_archived: bool) -> None:
    projects = _projects(settings, include_archived)
    if not projects:
        print('No projects yet. Add one: magnet project add "Name" --path FOLDER', file=out)
    for p in projects:
        _print(p, out)


def _print(p: ProjectView, out: TextIO) -> None:
    facts = [x for x in (p.type, p.stage, "archived" if p.archived else None) if x]
    print(f"{p.id:>3}  {p.name}" + (f"  ({', '.join(facts)})" if facts else ""), file=out)
    if p.description:
        print(f"     {p.description}", file=out)
    for i, path in enumerate(p.paths):
        print(
            f"     folder  {path}" + ("  (main)" if i == 0 and len(p.paths) > 1 else ""), file=out
        )
    for kind, value in p.aliases:
        print(f"     alias   {value}  ({kind})", file=out)
