"""M7.9, P8: the text in files is for the search only. It never decides, guesses or teaches
which project a file belongs to. Changing this needs a new test and the user's OK (D65).

Two locks: the code that decides cannot reach the text (also an import contract in
``pyproject.toml``), and the decisions are the same with text and without.
"""

from __future__ import annotations

import ast
import json
import tomllib
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

import magnet
from magnet.attribution import Decision, Outcome
from magnet.core.observations import ContextEvent, WindowObservation
from magnet.database.models import (
    AttributionOutcome,
    AttributionRow,
    ContextLogRow,
    FileEventSource,
    FileEventType,
    FileRow,
    ProjectFocusRow,
    ProjectRow,
    ReviewVia,
    SettingRow,
)
from magnet.database.repositories import files as repo
from magnet.database.repositories.files import FileFacts, OriginData
from magnet.engine import inbox
from magnet.engine.inputs import build_inputs, load_projects
from magnet.engine.learned import load_facts
from magnet.engine.reattribute import reattribute
from magnet.evaluation.evaluate import ENGINES
from magnet.evaluation.fixtures import Fixture, load
from magnet.evaluation.guard import CASES
from magnet.projects import registry
from magnet.projects.registry import ProjectChange
from magnet.text import permission
from magnet.text.store import FILE_NAME, FileText, TextStore
from tests.demo import Demo, fill
from tests.web import NOW

CODE = Path(magnet.__file__).parent
IDLE_MS = 300_000
FIXTURES = load(Path(__file__).resolve().parents[1] / "fixtures" / CASES)

# ------------------------------------------------------------------ the code


def sources() -> Iterator[tuple[str, ast.Module]]:
    for path in sorted(CODE.rglob("*.py")):
        name = path.relative_to(CODE).as_posix()
        yield name, ast.parse(path.read_text(encoding="utf-8"))


def imports_text(tree: ast.Module) -> bool:
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            found += [node.module, *(f"{node.module}.{a.name}" for a in node.names)]
    return any(f == "magnet.text" or f.startswith("magnet.text.") for f in found)


def test_who_may_use_the_text() -> None:
    """A new name here is a decision: does it only search, show, read or delete the text?"""
    users = {n for n, tree in sources() if not n.startswith("text/") and imports_text(tree)}
    assert users == {
        "api/routes/search.py", "api/routes/texts.py", "cli.py", "engine/engine.py",
        "engine/texts.py", "install.py", "search/cli.py", "search/query.py",
    }  # fmt: skip


def test_only_the_search_looks_into_the_text() -> None:
    """Without ``text_db`` a search finds by names alone. The inbox uses ``search/query.py``
    too, to show files, and must never pass it."""
    given = {
        name
        for name, tree in sources()
        for node in ast.walk(tree)
        if isinstance(node, ast.keyword) and node.arg == "text_db"
    }
    assert given == {"api/routes/search.py", "search/cli.py", "search/query.py"}
    naming = {n for n, _ in sources() if FILE_NAME in (CODE / n).read_text(encoding="utf-8")}
    opened = {n for n in naming if not n.startswith("text/")}
    assert opened <= {"engine/texts.py"}  # in its description only


def test_every_module_of_the_engine_is_in_the_contract_or_named_here() -> None:
    config = tomllib.loads((CODE.parent / "pyproject.toml").read_text(encoding="utf-8"))
    (contract,) = (
        c
        for c in config["tool"]["importlinter"]["contracts"]
        if c["forbidden_modules"] == ["magnet.text"]
    )
    locked = {m.removeprefix("magnet.engine.") for m in contract["source_modules"] if "engine" in m}
    decides_nothing = {
        "__init__", "commands", "engine", "forget", "gate", "health", "safety",
        "status_report", "texts",
    }  # fmt: skip
    assert locked | decides_nothing == {p.stem for p in (CODE / "engine").glob("*.py")}
    assert not locked & decides_nothing


# ------------------------------------------------------------------ the decisions


@contextmanager
def undone(session: Session) -> Iterator[None]:
    try:
        yield
    finally:
        session.rollback()


def put_into(session: Session, case: Fixture) -> FileRow:
    """An invented file of the accuracy guard, recorded as the engine does."""
    i = case.inputs
    ids = {}
    for p in i.projects:
        change = ProjectChange(
            name=p.name,
            add_paths=[(path, None) for path in p.paths],
            add_aliases=[a.value for a in p.aliases],
        )
        ids[p.id] = registry.add(session, change, 1)
    for w in i.windows:
        session.add(
            ContextLogRow(
                ts=w.ts, event=w.event, process_name=w.process_name, exe_path=w.exe_path,
                window_title=w.window_title, idle=w.idle, excluded=w.excluded,
            )
        )  # fmt: skip
        session.flush()
    if i.focus is not None:
        session.add(ProjectFocusRow(set_at=i.focus.since, project_id=ids[i.focus.project_id]))
    for a in i.file_activity:
        facts = FileFacts(path=a.path, ts=a.ts, size=1)
        repo.record_present(session, facts, FileEventType.CREATED, FileEventSource.WATCHER)
    origins = tuple(
        OriginData(
            o.source, host_url=o.host_url, referrer_url=o.referrer_url, tab_url=o.tab_url,
            download_started_at=o.download_started_at,
            raw={"window_since_ms": o.window.ts, "process_name": o.window.process_name,
                 "window_title": o.window.window_title} if o.window else {},
        )
        for o in i.file.origins
    )  # fmt: skip
    facts = FileFacts(
        path=i.file.path, ts=i.file.arrived_at, size=1, file_type=i.file.file_type,
        fs_modified_at=i.file.arrived_at, origins=origins,
    )  # fmt: skip
    source = FileEventSource.WATCHER if i.file.live else FileEventSource.RESCAN
    file = repo.record_present(session, facts, FileEventType.CREATED, source)
    session.flush()
    return session.get_one(FileRow, file)


def decide(session: Session, file: FileRow) -> Decision:
    """As when a file arrives (``LiveAttribution``), with the newest engine."""
    built = build_inputs(
        session,
        file,
        load_projects(session),
        idle_threshold_ms=IDLE_MS,
        reviews=load_facts(session),
    )
    return list(ENGINES.values())[-1]().decide(built.inputs)


def misleading(session: Session) -> str:
    """Text that names every project, in all the ways that count elsewhere."""
    words = [
        w for p in load_projects(session) for w in (p.name, *p.paths, *(a.value for a in p.aliases))
    ]
    return "\n".join(words * 20)


def turn_text_on(session: Session, store: TextStore) -> None:
    """Every folder is on, and every file has text."""
    folders = json.dumps([["C:\\", True], ["D:\\", True]])
    session.merge(SettingRow(key=permission.FOLDERS_KEY, value_json=folders))
    body = misleading(session)
    for file in session.scalars(select(FileRow)):
        size, modified = file.size or 0, file.fs_modified_at or 0
        text = FileText(file.id, file.public_id, file.current_path, size, modified, body)
        store.put(text, NOW)
    session.flush()


@pytest.fixture
def store(migrated_db: Path) -> TextStore:
    return TextStore(migrated_db.parent)


def test_the_accuracy_guard_decides_the_same_with_text(s: Session, store: TextStore) -> None:
    """All its invented files, recorded in a database: once without text, once with."""
    assert len(FIXTURES) > 40
    outcomes: set[Outcome] = set()
    for case in FIXTURES:
        with undone(s):
            file = put_into(s, case)
            without = decide(s, file)
            turn_text_on(s, store)
            assert store.body(file.public_id), case.name
            assert decide(s, file) == without, case.name  # scores and reasons too
            store.clear()
        outcomes.add(without.outcome)
        # Recorded as it should be: the database leads to the decision of the guard itself.
        # What was learned is not in it; the next test has answers.
        if not case.inputs.learned:
            plain = list(ENGINES.values())[-1]().decide(case.inputs)
            assert (without.outcome, without.project_id) == (plain.outcome, plain.project_id), (
                case.name
            )
    assert {Outcome.AUTO, Outcome.UNSURE} <= outcomes


def test_the_same_words_in_a_window_title_do_change_decisions(s: Session) -> None:
    """Or the test above would prove nothing: the words are ones that count."""
    changed = 0
    for case in FIXTURES:
        with undone(s):
            file = put_into(s, case)
            before = decide(s, file)
        title = f"main.py - {case.inputs.projects[-1].name} - Visual Studio Code"
        seen = WindowObservation(
            case.inputs.file.arrived_at - 500, ContextEvent.FOREGROUND, "Code.exe",
            window_title=title,
        )  # fmt: skip
        inputs = replace(case.inputs, windows=(*case.inputs.windows, seen))
        with undone(s):
            changed += decide(s, put_into(s, replace(case, inputs=inputs))) != before
    assert changed > len(FIXTURES) / 2


def test_answers_learning_and_deciding_again_are_the_same(
    s: Session, d: Demo, store: TextStore
) -> None:
    fill(s, NOW)
    unsure = select(AttributionRow.file_id).where(
        AttributionRow.outcome == AttributionOutcome.UNSURE
    )
    waiting = list(s.scalars(select(FileRow.public_id).where(FileRow.id.in_(unsure))))
    atlas = s.scalars(select(ProjectRow.public_id)).first()
    assert atlas is not None and len(waiting) > 3
    inbox.answer(s, waiting[:3], atlas, ReviewVia.INBOX, NOW - 1)
    engine = list(ENGINES.values())[-1]()

    def everything() -> list[object]:
        summary = reattribute(s, engine, idle_threshold_ms=IDLE_MS, now_ms=NOW, everything=True)
        assert summary.considered > 10 and not summary.failed
        rows = s.scalars(
            select(AttributionRow)
            .where(AttributionRow.superseded_by.is_(None))
            .order_by(AttributionRow.file_id)
        )
        decided = [(r.file_id, r.outcome, r.project_id, r.score, r.candidates_json) for r in rows]
        shown = inbox.items(s, [inbox.file_id(s, f) for f in waiting])
        return [decided, load_facts(s), shown]

    without = everything()
    turn_text_on(s, store)
    assert len(store.entries()) > 10
    assert everything() == without
