"""M4.5: ``magnet search`` shows how a search was read, then the files."""

from __future__ import annotations

import io
import re
import shutil
from collections.abc import Iterator
from datetime import datetime
from itertools import combinations
from pathlib import Path
from typing import get_args

import pytest
from sqlalchemy.orm import Session

from magnet.cli import main
from magnet.core.clock import datetime_to_ms
from magnet.core.observations import ContextEvent
from magnet.core.terminal import clean
from magnet.database import migrate
from magnet.database.engine import create_db_engine
from magnet.database.models import (
    AttributionOutcome,
    ContextLogRow,
    FileEventSource,
    FileEventType,
    FileRow,
    FileStatus,
    OriginSource,
    ReviewVerdict,
    ReviewVia,
)
from magnet.database.repositories import attributions
from magnet.database.repositories import files as repo
from magnet.database.repositories.files import FileFacts, OriginData
from magnet.projects import registry
from magnet.projects.registry import ProjectChange
from magnet.search import index
from magnet.search.cli import query_text
from magnet.search.parser import (
    AppFilter,
    DateFilter,
    DomainFilter,
    DownloadFilter,
    Filter,
    ProjectFilter,
    TypeFilter,
)

DOWNLOADS = r"C:\Users\sam\Downloads"


def local(day: int, hour: int = 12, month: int = 11) -> int:
    return datetime_to_ms(datetime(2026, month, day, hour).astimezone())


def run(*words: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = main(["search", *words], out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def found(*words: str) -> str:
    code, out, err = run(*words)
    assert (code, err) == (0, "")
    return out


@pytest.fixture
def db(isolated_env: Path, migrated_db: Path) -> Path:
    path = isolated_env / "Magnet" / "magnet.db"
    path.parent.mkdir()
    shutil.copyfile(migrated_db, path)
    return path


@pytest.fixture
def s(db: Path) -> Iterator[Session]:
    engine = create_db_engine(db)
    with Session(engine) as session:
        yield session
    engine.dispose()


def record(
    s: Session,
    name: str,
    file_type: str,
    ts: int,
    *origins: OriginData,
    baseline: bool = False,
    status: FileStatus = FileStatus.PRESENT,
) -> int:
    path = rf"{DOWNLOADS}\{name}"
    facts = FileFacts(
        path=path, ts=ts, file_type=file_type, fs_created_at=ts, baseline=baseline, origins=origins
    )
    file_id = repo.record_present(s, facts, FileEventType.CREATED, FileEventSource.WATCHER)
    s.get_one(FileRow, file_id).status = status
    index.update(s, file_id)
    return file_id


def window(s: Session, ts: int, app: str, title: str) -> None:
    s.add(ContextLogRow(ts=ts, event=ContextEvent.FOREGROUND, process_name=app, window_title=title))
    s.flush()


def decide(
    s: Session, file_id: int, outcome: AttributionOutcome, project_id: int | None = None
) -> int:
    decision = attributions.NewAttribution(
        file_id=file_id,
        outcome=outcome,
        project_id=project_id,
        score=0.92 if project_id else 0.0,
        margin=0.0,
        candidates_json="{}",
        checks_json=None,
        engine_version="test-1",
        context_as_of=1,
        learned_as_of=None,
        decided_at=1,
        has_titles=False,
    )
    return attributions.add(s, decision)


# ------------------------------------------------------------------ the whole output


def test_how_it_was_read_and_what_was_found(s: Session) -> None:
    change = ProjectChange(name="Smart Task Manager", add_aliases=["STM"])
    stm = registry.add(s, change, 1)
    window(s, local(12, 9), "Firefox.exe", "Plan \u2013 Docs")
    zone = OriginData(
        OriginSource.ZONE_IDENTIFIER, zone_id=3, host_url="https://docs.example.com/plan?token=x"
    )
    plan = record(s, "plan.pdf", "pdf", local(12, 9), zone)
    decide(s, plan, AttributionOutcome.AUTO, stm)
    record(s, "plan.docx", "document", local(12, 9))
    s.commit()
    assert found("plan", "PDFs", "from", "12", "November", "2026", "project:STM") == (
        "Read as:\n"
        "  PDFs                   type: pdf\n"
        "  from 12 November 2026  arrived: Thu 12 Nov 2026\n"
        "  project:STM            project: Smart Task Manager\n"
        "  plan                   text in the name, window title or website\n"
        "\n"
        "1 file, newest first:\n"
        "\n"
        "plan.pdf\n"
        "  type      pdf\n"
        "  arrived   Thu 12 Nov 2026 09:00\n"
        rf"  path      {DOWNLOADS}\plan.pdf" + "\n"
        "  project   Smart Task Manager  (0.92)\n"
        '  window    firefox.exe: "Plan \u2013 Docs"\n'
        "  website   docs.example.com\n"
    )


def test_a_missing_file_shows_where_it_was(s: Session) -> None:
    record(s, "gone.txt", "document", local(12), status=FileStatus.MISSING)
    record(s, "gone away.txt", "document", local(12), status=FileStatus.MOVED_PROBABLE)
    record(s, "gone not.txt", "document", local(12))
    s.commit()
    out = found("gone", "--status", "missing")
    assert "  --status  status: missing\n" in out and "1 file," in out
    assert rf"  last seen {DOWNLOADS}\gone.txt  (not there any more)" in out
    assert "(probably moved)" in found("gone", "--status", "moved")


def test_every_filter_is_shown(s: Session) -> None:
    out = found(
        *[
            "downloads",
            "from",
            "github.com",
            "pdfs",
            "images",
            "in",
            "Photoshop",
            "from",
            "november",
            "2026",
        ],
        "project:nobody",
        "--outcome",
        "unsure",
    )
    head, _, rest = out.partition("\n\n")
    assert [line.split("  ")[-1].strip() for line in head.splitlines()[1:]] == [
        "source: downloaded from the internet",
        "website: github.com",
        "type: pdf",
        "or type: image",
        "app in front: photoshop",
        "arrived: Sun 01 Nov 2026 to Mon 30 Nov 2026",
        "project: none has this name (see: magnet project list)",
        "outcome: unsure",
    ]
    assert rest == "No files found.\n"


# One for each kind of filter: how it is typed, and how it must be shown.
SHOWN = {
    TypeFilter: ("pdfs", "type: pdf"),
    DateFilter: ("november 2026", "arrived: Sun 01 Nov 2026 to Mon 30 Nov 2026"),
    DownloadFilter: ("downloads", "source: downloaded from the internet"),
    DomainFilter: ("from github.com", "website: github.com"),
    AppFilter: ("in photoshop", "app in front: photoshop"),
    ProjectFilter: ("project:atlas", "project: Atlas"),
}


def test_filters_are_shown_alone_in_pairs_and_together(s: Session) -> None:
    """GATE M4: every parsed query shows its filters."""
    assert set(SHOWN) == set(get_args(Filter))  # a new kind must be added here
    registry.add(s, ProjectChange(name="Atlas"), 1)
    s.commit()
    parts = [*SHOWN.values(), ("zeppelin", "text in the name, window title or website")]
    for size in (1, 2, len(parts)):
        for chosen in combinations(parts, size):
            for order in (chosen, chosen[::-1]):
                head = found(" ".join(typed for typed, _ in order)).partition("\n\n")[0]
                shown = {tuple(re.split(" {2,}", line.strip())) for line in head.splitlines()[1:]}
                assert shown == set(order)


def test_what_is_known_about_the_project(s: Session) -> None:
    atlas = registry.add(s, ProjectChange(name="Atlas"), 1)
    for name, outcome in (("sure", "auto"), ("unsure", "unsure"), ("nothing", "unattributed")):
        kind = AttributionOutcome(outcome)
        project_id = atlas if kind is AttributionOutcome.AUTO else None
        decide(s, record(s, f"{name}.txt", "document", local(12)), kind, project_id)
    said = decide(s, record(s, "said.txt", "document", local(12)), AttributionOutcome.UNSURE)
    attributions.review(s, said, ReviewVerdict.INCORRECT, atlas, ReviewVia.INBOX, 2)
    record(s, "undecided.txt", "document", local(12))
    s.commit()
    shown = {}
    for block in found().split("\n\n")[2:]:
        name, *facts = block.splitlines()
        shown[name] = [f.split(maxsplit=1)[1] for f in facts if f.split()[0] in ("project", "why")]
    assert shown == {
        "sure.txt": ["Atlas  (0.92)"],
        "unsure.txt": ["not sure yet"],
        "nothing.txt": ["none"],
        "said.txt": ["Atlas", "You said so."],
        "undecided.txt": [],
    }


def test_newest_files_without_a_query_and_the_limit(s: Session) -> None:
    for i in range(12):
        record(s, f"n{i:02}.txt", "document", local(1 + i))
    record(s, "old.txt", "document", local(1, month=10), baseline=True)
    s.commit()
    out = found()
    assert out.startswith("Nothing to look for: these are the newest files.\n\n13 files,")
    assert "n11.txt" in out and "n02.txt" in out and "n01.txt" not in out
    assert out.endswith("10 of 13 shown. For more: --limit N\n")
    out = found("--limit", "13")
    assert "shown" not in out
    assert "created   Thu 01 Oct 2026 12:00  (before Magnet)" in out


def test_names_and_titles_cannot_control_the_terminal(s: Session) -> None:
    window(s, local(12), "app.exe", "a\x1b[2Jb\nc")
    record(s, "invoice\u202efdp.exe", "executable", local(12))
    s.commit()
    out = found("invoice")
    assert '"a [2Jb c"' in out
    assert "\x1b" not in out and "\u202e" not in out
    assert clean("x" * 200) == "x" * 107 + "..." and clean("x" * 200, None) == "x" * 200


def test_a_terminal_without_a_character_shows_another(s: Session) -> None:
    record(s, "\u65e5\u672c.txt", "document", local(12))
    s.commit()
    raw = io.BytesIO()
    out = io.TextIOWrapper(raw, encoding="cp1252")
    assert main(["search"], out=out) == 0
    out.flush()
    assert b"??.txt" in raw.getvalue()


# ------------------------------------------------------------------ what is typed


@pytest.mark.parametrize(
    ("words", "text"),
    [
        ([], ""),
        (["PDFs", "from", "last", "week"], "PDFs from last week"),
        (["PDFs from last week"], "PDFs from last week"),  # all of it in quotes
        (["annual report", "pdf"], '"annual report" pdf'),
        (["project:Smart Task Manager", "pdf"], "project:Smart Task Manager pdf"),
        (['say "hi" now', "pdf"], 'say "hi" now pdf'),
    ],
)
def test_the_query_as_it_was_typed(words: list[str], text: str) -> None:
    assert query_text(words) == text


def test_a_project_name_with_spaces_after_the_shell_took_the_quotes(s: Session) -> None:
    registry.add(s, ProjectChange(name="Smart Task Manager"), 1)
    s.commit()
    for words in (["project:Smart Task Manager"], ["project:Smart Task Manager", "pdf"]):
        assert "project: Smart Task Manager\n" in found(*words)


@pytest.mark.parametrize("limit", ["0", "1001", "-1", "many"])
def test_bad_limit_is_a_usage_error(limit: str, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["search", "--limit", limit])
    assert exc.value.code == 2
    assert "--limit" in capsys.readouterr().err


# ------------------------------------------------------------------ the database


def test_without_a_database(isolated_env: Path) -> None:
    assert "No database yet" in found("pdf")
    assert not (isolated_env / "Magnet" / "magnet.db").exists()


def test_an_older_database_asks_for_a_restart(db: Path) -> None:
    migrate.downgrade(db, "0009")
    code, out, err = run("pdf")
    assert (code, out) == (1, "") and "restart the engine" in err
    assert migrate.current_revision(db) == "0009"  # searching never updates it


def test_search_changes_nothing(s: Session, db: Path) -> None:
    record(s, "a.pdf", "pdf", local(12))
    s.commit()
    before = db.read_bytes()
    found("pdf")
    assert db.read_bytes() == before
