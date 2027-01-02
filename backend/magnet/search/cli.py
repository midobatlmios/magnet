"""``magnet search``: find files, and see how the search was read (spec §7, M4.5, D43).

Opens the database read-only: it works while the engine records, and changes nothing.
"""

from __future__ import annotations

import argparse
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import TextIO

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from magnet.core.clock import Clock, SystemClock, ms_to_datetime
from magnet.core.config import Settings
from magnet.core.errors import DatabaseError
from magnet.core.terminal import clean
from magnet.database import migrate
from magnet.database.engine import read_only_url
from magnet.database.models import AttributionOutcome, FileStatus
from magnet.search.meaning import meaning
from magnet.search.query import FoundFile, SearchResult, search
from magnet.text.store import FILE_NAME

NO_DATABASE = "No database yet: start the engine first (magnet run)."
LIMIT = 10
STATUSES = {
    "present": FileStatus.PRESENT,
    "missing": FileStatus.MISSING,
    "moved": FileStatus.MOVED_PROBABLE,
}
EXAMPLES = """examples:
  magnet search PDFs from last week project:STM
  magnet search screenshots in VS Code yesterday
  magnet search logo from github.com
  magnet search "annual report" november 2026
  magnet search invoice --status missing

Words in quotes next to other words are searched as they are."""


def add_parser(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = commands.add_parser(
        "search",
        help="find files by name, type, date, project, app, website or the text in them",
        epilog=EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("query", nargs="*", metavar="WORD", help="nothing: the newest files")
    p.add_argument("--status", choices=STATUSES, help="only files that are (not) there any more")
    p.add_argument(
        "--outcome", choices=[o.value for o in AttributionOutcome], help="only files decided so"
    )
    p.add_argument("--limit", type=_limit, default=LIMIT, metavar="N", help=f"normally {LIMIT}")


def _limit(text: str) -> int:
    if not text.isdecimal() or not 1 <= int(text) <= 1000:
        raise argparse.ArgumentTypeError("a number from 1 to 1000")
    return int(text)


def query_text(words: Sequence[str]) -> str:
    """The query as it was typed. The shell takes quotes away, but of several arguments one
    with a space in it was quoted; a single one is the whole query."""
    if len(words) == 1:
        return words[0]
    quoted = (" " in w and '"' not in w and not w.casefold().startswith("project:") for w in words)
    return " ".join(f'"{w}"' if q else w for w, q in zip(words, quoted, strict=True))


@contextmanager
def reader(settings: Settings) -> Iterator[Session]:
    """The database, only to read. Refuses one that is older than the code."""
    if migrate.current_revision(settings.db_path) != migrate.head_revision():
        raise DatabaseError(
            "the database is older than this Magnet: restart the engine (or the PC), then try again"
        )
    db = create_engine(read_only_url(settings.db_path))
    try:
        with Session(db) as session:
            yield session
    finally:
        db.dispose()


def plain_output(out: TextIO) -> None:
    """Show another character for one the terminal does not have, instead of failing."""
    if hasattr(out, "reconfigure"):
        out.reconfigure(errors="replace")


def run(
    args: argparse.Namespace, settings: Settings, out: TextIO, clock: Clock | None = None
) -> int:
    if not settings.db_path.exists():
        print(NO_DATABASE, file=out)
        return 0
    today = ms_to_datetime((clock or SystemClock()).now_ms()).astimezone().date()
    with reader(settings) as session:
        result = search(
            session,
            query_text(args.query),
            today,
            statuses=[STATUSES[args.status]] if args.status else (),
            outcomes=[AttributionOutcome(args.outcome)] if args.outcome else (),
            limit=args.limit,
            text_db=settings.data_dir / FILE_NAME,
        )
    plain_output(out)
    _print_reading(result, args, out)
    _print_files(result, out)
    return 0


# ------------------------------------------------------------------ how it was read


def _print_reading(result: SearchResult, args: argparse.Namespace, out: TextIO) -> None:
    query = result.query
    rows: list[tuple[str, str]] = []
    seen: set[str] = set()
    for m in query.matches:
        kind, value = meaning(m.filter, result)
        rows.append(
            (query.text[m.start : m.end], f"{'or ' if kind in seen else ''}{kind}: {value}")
        )
        seen.add(kind)
    rows += [
        (f"--{o}", f"{o}: {getattr(args, o)}") for o in ("status", "outcome") if getattr(args, o)
    ]
    places = (
        "name, window title, website or file"
        if result.with_text
        else ("name, window title or website")
    )
    rows += [(word, f"text in the {places}") for word in query.words]
    if not rows:
        print("Nothing to look for: these are the newest files.", file=out)
        return
    print("Read as:", file=out)
    typed = [clean(t, 40) for t, _ in rows]
    width = max(map(len, typed))
    for text, (_, read_as) in zip(typed, rows, strict=True):
        print(f"  {text:<{width}}  {clean(read_as)}", file=out)


# ------------------------------------------------------------------ the files


def _print_files(result: SearchResult, out: TextIO) -> None:
    print(file=out)
    if result.text_busy:
        print("The text inside files could not be searched just now. Try again soon.\n", file=out)
    if not result.files:
        print("No files found.", file=out)
        return
    last = ""
    if result.by_text:
        last = f"; {result.by_text:,} found by the text inside, shown last"
        if result.by_text == result.total:
            last = ", found by the text inside"
    print(
        f"{result.total:,} {'file' if result.total == 1 else 'files'}, newest first{last}:",
        file=out,
    )
    for file in result.files:
        print(file=out)
        print(clean(file.name), file=out)
        if (piece := result.pieces.get(file.public_id)) is not None:
            shown = clean("".join(p.text for p in piece), None)
            print(f"  {'in it':<9} {shown or 'found in the text'}", file=out)
        for label, value in _facts(file):
            print(f"  {label:<9} {value}", file=out)
    if result.total > len(result.files):
        print(file=out)
        print(f"{len(result.files)} of {result.total:,} shown. For more: --limit N", file=out)


def _facts(file: FoundFile) -> list[tuple[str, str]]:
    when = ms_to_datetime(file.arrived_at).astimezone().strftime("%a %d %b %Y %H:%M")
    place = {
        FileStatus.PRESENT: "path",
        FileStatus.MISSING: "last seen",
        FileStatus.MOVED_PROBABLE: "last seen",
    }[file.status]
    gone = {
        FileStatus.PRESENT: "",
        FileStatus.MISSING: "  (not there any more)",
        FileStatus.MOVED_PROBABLE: "  (probably moved)",
    }[file.status]
    facts = [
        ("type", file.type or "unknown"),
        ("created", f"{when}  (before Magnet)") if file.baseline else ("arrived", when),
        (place, clean(file.path, None) + gone),
    ]
    if file.moved_to is not None:
        facts.append(("now", clean(file.moved_to.path, None) + "  (the same content)"))
    if file.project:
        decided = file.outcome is AttributionOutcome.AUTO and not file.reviewed
        score = f"  ({file.score:.2f})" if decided and file.score is not None else ""
        facts.append(("project", clean(file.project) + score))
    elif file.outcome is not None:
        undecided = file.outcome is AttributionOutcome.UNSURE and not file.reviewed
        facts.append(("project", "not sure yet" if undecided else "none"))
    if file.app or file.title:
        title = f'"{file.title}"' if file.title else ""
        facts.append(("window", clean(": ".join(x for x in (file.app, title) if x))))
    if file.domains:
        facts.append(("website", clean(", ".join(file.domains))))
    if file.explanation:
        facts.append(("why", clean(file.explanation, None)))
    return facts
