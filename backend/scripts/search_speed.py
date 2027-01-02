"""M4.7 speed check (spec §7): a search takes less than 200 ms with 100,000 files.

Makes a database with invented files in a temp folder, times searches of every kind on
it the way ``magnet search`` runs them (read-only), and deletes it again. Your own
database is never opened.

What the invented data is like, so that the numbers mean something:

- names, addresses, window titles, decisions and events are about as long and as many as
  in real use, or more (no title has expired);
- the index is filled by Magnet's own code (``search/index.py``), not by this script;
- arrival times are in no order, which is more work than in real use;
- one file in five has text in it, 300 words on average and up to 20,000 (M7.7).

Each search runs once on a new connection ("first"), then ``--runs`` times. The verdict
uses the median, and the slowest run is shown next to it. Exit code 1 if a median is over
the target. The project history is timed too, for information: the target is for searches.

Usage::

    python scripts/search_speed.py [--files 100000] [--runs 5] [--limit-ms 200]
"""

from __future__ import annotations

import argparse
import random
import sqlite3
import statistics
import sys
import tempfile
import time
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from magnet.attribution import explanations
from magnet.attribution.types import Candidate, Checks, Decision, Evidence, Family, Outcome
from magnet.database import migrate
from magnet.database.engine import create_db_engine, read_only_url
from magnet.database.models import AttributionOutcome, FileStatus
from magnet.search import index
from magnet.search.dates import Period
from magnet.search.history import history
from magnet.search.query import SearchResult, search
from magnet.text.store import FILE_NAME, FileText, TextStore

FILES = 100_000
LIMIT_MS = 200.0
TODAY = date(2026, 12, 22)
NOW = Period(TODAY, TODAY).bounds_ms()[1]
MINUTE = 60_000
DAY = 24 * 60 * MINUTE

PROJECTS = 20
WORDS = (
    *("report", "invoice", "atlas", "harbor", "plan", "draft", "final", "notes", "design"),
    *("logo", "budget", "export", "data", "model", "scan", "letter", "photo", "menu", "order"),
    *("client", "backend", "summary", "meeting", "contract"),
)
TYPES = {"pdf": "pdf", "png": "image", "py": "code", "docx": "document", "zip": "archive"}
HOSTS = ("github.com", "codeload.github.com", "mail.example.com", "cdn.example.org")
APPS = ("Code.exe", "firefox.exe", "Photoshop.exe", "explorer.exe", "WINWORD.EXE", "Bizagi.exe")

# One of every kind of search, then those with the most to do.
SEARCHES = {
    "nothing (the newest files)": "",
    "type": "PDFs",
    "screenshots": "screenshots",
    "last week": "last week",
    "this year": "this year",
    "downloads": "downloads",
    "website": "from github.com",
    "app in front": "in photoshop",
    "word": "invoice",
    "two words": "report atlas",
    "one file": "99871",
    "word nobody used": "zeppelin",
    "part of every name": "file",
    "two letters": "re",
    "one letter": "e",
    "project": 'project:"Project 3"',
    "project by its alias": "project:client5",
    "project with one merged into it": 'project:"Project 1"',
    "two projects": 'project:"Project 3" project:"Project 7"',
    "example of the spec": 'PDFs from last week project:"Project 3"',
    "every filter": 'report PDFs this year from github.com in photoshop project:"Project 3"',
}

IN_TEXT = {
    "text: word": "invoice",
    "text: two words": "report atlas",
    "text: word in every text": "the",
    "text: two letters": "re",
    "text: part of every name": "file",
    "text: one file": "number4000",
    "text: word nobody used": "zeppelin",
    "text: with filters": 'the PDFs this year project:"Project 3"',
    "text: three words": "invoice number4000 budget",
    "text: of a file that changed": "outdated",
}


# ------------------------------------------------------------------ invented data


def _decision(project: int, outcome: Outcome) -> str:
    def evidence(pid: int, *families: Family) -> tuple[Evidence, ...]:
        title = f"notes.md - p{pid} - Visual Studio Code"
        return tuple(Evidence(pid, f, 0.6, "Code had it open", NOW, title) for f in families)

    other = project % PROJECTS + 1
    return explanations.to_json(
        Decision(
            outcome=outcome,
            engine_version="speed-1",
            context_as_of=NOW,
            project_id=project if outcome is Outcome.AUTO else None,
            candidates=(
                Candidate(project, 0.84, evidence(project, Family.DIRECT, Family.SESSION)),
                Candidate(other, 0.31, evidence(other, Family.SESSION)),
            ),
            checks=Checks(strength=True, margin=True, not_ambient_only=True, no_contradiction=True),
        )
    )


SYLLABLES = [a + b for a in "bcdfglmnprstv" for b in "aeiou"]


def _text(rnd: random.Random, number: int) -> str:
    """Words as in real texts: some are in all of them, each of ``WORDS`` in about one of
    eight, and most of 60,000 others in only a few."""
    count = 20_000 if number % 1000 == 0 else rnd.randint(50, 550)
    words = [*rnd.sample(WORDS, 3), f"number{number}"]
    for _ in range(count):
        if rnd.random() < 0.3:
            words.append(rnd.choice(("the", "de", "and", "la")))
        else:
            n = int(60_000 * rnd.random() ** 4)
            words.append("".join(SYLLABLES[n // 65**k % 65] for k in range(3)))
    rnd.shuffle(words)
    return " ".join(words)


def _store(path: Path, texts: list[tuple[int, str, str, int, int, str]]) -> None:
    """The first through Magnet's own code, which makes the tables; the rest in one go."""
    store = TextStore(path.parent)
    store.put(FileText(*texts[0]), 1)
    db = sqlite3.connect(path)
    with db:
        db.executemany(
            "INSERT INTO texts (id, file, place, size, modified, read_at, cut, tries, pages, body) "
            "VALUES (?, ?, ?, ?, ?, 1, 0, 0, '[]', ?)",
            texts[1:],
        )
    db.close()


def build(db: Path, files: int = FILES, seed: int = 4) -> None:
    """A database at the newest version with ``files`` invented files."""
    rnd = random.Random(seed)  # noqa: S311 - invented data, not a secret
    rows: dict[str, list[tuple[Any, ...]]] = {}
    texts: list[tuple[int, str, str, int, int, str]] = []

    def add(table_and_columns: str, *values: Any) -> None:
        rows.setdefault(table_and_columns, []).append(values)

    for p in range(1, PROJECTS + 2):
        add(
            "projects(id,public_id,name,created_at,updated_at,archived)",
            *(p, f"p{p}", f"Project {p}", 1, 1, 0),
        )
        # Project 4 is inside the folder of project 3.
        folder = r"C:\work\p3\sub\p4" if p == 4 else rf"C:\work\p{p}"
        add(
            "project_paths(project_id,path,path_key,is_primary)",
            *(p, folder, folder.casefold(), 1),
        )
        add(
            "project_aliases(project_id,kind,value,value_key,source)",
            *(p, "name", f"client{p}", f"client{p}", "user"),
        )
    add("project_merges(project_id,into_id,merged_at)", PROJECTS + 1, 1, NOW)

    auto = {p: _decision(p, Outcome.AUTO) for p in range(1, PROJECTS + 1)}
    unsure = _decision(1, Outcome.UNSURE)
    event = "file_events(file_id,event_type,old_path,new_path,ts,source)"
    for i in range(1, files + 1):
        baseline = rnd.random() < 0.3
        live = not baseline and rnd.random() < 0.6
        ts = NOW - rnd.randrange(365 * DAY)
        ext = rnd.choice(list(TYPES))
        name = f"{rnd.choice(WORDS)}_{rnd.choice(WORDS)}_file_{i}.{ext}"
        project = rnd.randint(1, PROJECTS)
        if rnd.random() < 0.4:
            inside = r"p3\sub\p4" if project == 4 else f"p{project}"
            folder = rf"C:\work\{inside}\src\{rnd.choice(WORDS)}"
        else:
            folder = rf"C:\Users\sam\Downloads\{rnd.choice(WORDS)}"
        path = rf"{folder}\{name}"
        status = rnd.choices(list(FileStatus), (96, 3, 1))[0]
        add(
            "files(id,public_id,original_name,current_path,path_key,file_type,first_seen_at,"
            "last_seen_at,status,baseline,fs_created_at,size,fs_modified_at)",
            *(i, f"f{i}", name, path, path.casefold(), TYPES[ext], ts, ts),
            *(status.value, int(baseline), ts - DAY, 1000, ts),
        )
        if i % 5 == 0:
            body = _text(rnd, i)
            # One file changed since: then all texts are compared with their files.
            size, body = (999, f"{body} outdated") if i == 5 else (1000, body)
            texts.append((i, f"f{i}", path, size, ts, body))
        add(event, i, "created", None, path, ts, "watcher" if live else "rescan")
        if rnd.random() < 0.2:
            for n in range(rnd.randint(1, 5)):
                add(event, i, "modified", None, path, min(NOW - 1, ts + n * MINUTE), "watcher")
        app = rnd.choice(APPS)
        title = f"{rnd.choice(WORDS)} {rnd.choice(WORDS)} - {rnd.choice(WORDS)} - {app[:-4]}"
        if live:
            add(
                "context_log(ts,event,process_name,window_title)",
                *(ts, "foreground", app, title),
            )
        origin = "file_origins(file_id,source,zone_id,host_url,referrer_url,raw_json)"
        if rnd.random() < 0.3:
            host = rnd.choice(HOSTS)
            url = f"https://{host}/{rnd.choice(WORDS)}/{name}"
            add(origin, i, "zone_identifier", 3, url, f"https://{host}/", None)
        elif ext == "png" and live and rnd.random() < 0.5:
            raw = f'{{"process_name": "{app}", "window_title": "{title}", "context_at_ms": {ts}}}'
            add(origin, i, "screenshot", None, None, None, raw)
        if baseline or rnd.random() < 0.15:
            continue
        decision = (
            "attributions(id,file_id,outcome,project_id,score,margin,candidates_json,"
            "engine_version,context_as_of,decided_at,has_titles,superseded_by)"
        )
        sure = rnd.random() < 0.4
        chosen = ("auto", project, 0.84, 0.53, auto[project]) if sure else None
        values = chosen or ("unsure", None, 0.5, 0.1, unsure)
        add(decision, files + i, i, *values, "speed-1", ts, ts, 1, None)
        if rnd.random() < 0.2:  # decided again since
            old = ("unsure", None, 0.5, 0.1, unsure)
            add(decision, i, i, *old, "speed-0", ts, ts, 1, files + i)
        if rnd.random() < 0.2:
            verdict = "correct" if sure else "incorrect"
            right = project if rnd.random() < 0.7 else None
            add(
                "reviews(attribution_id,verdict,correct_project_id,reviewed_at,via)",
                *(files + i, verdict, project if sure else right, ts + DAY, "inbox"),
            )
    for i in range(1, 2_001):
        start = NOW - i * 4 * 60 * MINUTE
        add(
            "activity_sessions(id,started_at,ended_at,end_reason)",
            *(i, start, start + 90 * MINUTE, "idle"),
        )
        add(
            "session_projects(session_id,project_id,share,confidence)",
            *(i, rnd.randint(1, PROJECTS), 0.5, 0.9),
        )

    _store(db.with_name(FILE_NAME), texts)
    migrate.upgrade(db)
    engine = create_db_engine(db)
    try:
        with Session(engine) as session:
            connection = session.connection()
            for target, values_of_all in rows.items():
                marks = ",".join("?" * len(values_of_all[0]))
                connection.exec_driver_sql(
                    f"INSERT INTO {target} VALUES ({marks})",  # noqa: S608 - fixed names
                    values_of_all,
                )
            while index.add_missing(session, 10_000) == 10_000:
                pass
            session.commit()
    finally:
        engine.dispose()


# ------------------------------------------------------------------ timing


def _ms(work: Callable[[], object]) -> float:
    start = time.perf_counter()
    work()
    return (time.perf_counter() - start) * 1000


def measure(db: Path, work: Callable[[Session], object], runs: int) -> tuple[float, float, float]:
    """(first run on a new connection, median and slowest of the runs after it), in ms"""
    engine = create_engine(read_only_url(db))
    try:
        with Session(engine) as session:
            first = _ms(lambda: work(session))
            later = [_ms(lambda: work(session)) for _ in range(runs)]
    finally:
        engine.dispose()
    return first, statistics.median(later), max(later)


def main() -> int:
    p = argparse.ArgumentParser(description="Time searches on a database of invented files.")
    p.add_argument("--files", type=int, default=FILES)
    p.add_argument("--runs", type=int, default=5)
    p.add_argument("--limit-ms", type=float, default=LIMIT_MS)
    args = p.parse_args()
    with tempfile.TemporaryDirectory(prefix="magnet-speed-") as folder:
        db = Path(folder) / "magnet.db"
        seconds = _ms(lambda: build(db, args.files)) / 1000
        size = db.stat().st_size / 1_048_576
        print(f"{args.files:,} invented files, {size:.0f} MB, made in {seconds:.0f} s\n")
        print(f"{'search':34}{'files':>8}{'first':>9}{'median':>9}{'slowest':>9}  (ms)")
        medians: list[float] = []
        slowest = 0.0

        def show(label: str, run: Callable[[Session], SearchResult]) -> None:
            nonlocal slowest
            found: list[int] = []
            first, median, worst = measure(db, lambda s: found.append(run(s).total), args.runs)
            medians.append(median)
            slowest = max(slowest, first, worst)
            print(f"{label:34}{found[0]:>8,}{first:>9.1f}{median:>9.1f}{worst:>9.1f}")

        for label, text in SEARCHES.items():
            show(label, lambda s, text=text: search(s, text, TODAY))  # type: ignore[misc]
        missing, unsure = [FileStatus.MISSING], [AttributionOutcome.UNSURE]
        show("only missing files", lambda s: search(s, "", TODAY, statuses=missing))
        show("only undecided files", lambda s: search(s, "", TODAY, outcomes=unsure))

        # The same words, now also in the text of the files; the last ones are only there.
        text_db = db.with_name(FILE_NAME)
        print(f"\nwith the text of {args.files // 5:,} files, {text_db.stat().st_size >> 20} MB")
        for label, text in IN_TEXT.items():
            show(label, lambda s, text=text: search(s, text, TODAY, text_db=text_db))  # type: ignore[misc]

        print("\nproject history (no target)")
        for days in (7, 365):
            since = NOW - days * DAY
            times = measure(db, lambda s, since=since: history(s, 3, since, NOW), args.runs)  # type: ignore[misc]
            print(f"{f'last {days} days':42}" + "".join(f"{ms:>9.1f}" for ms in times))
    over = sum(m > args.limit_ms for m in medians)
    verdict = f"{over} OVER" if over else "all under"
    print(f"\n{len(medians)} searches, {verdict} {args.limit_ms:.0f} ms (median).")
    print(f"Slowest single run: {slowest:.0f} ms.")
    return 1 if over else 0


if __name__ == "__main__":
    sys.exit(main())
