"""M6.7: end Magnet in the middle of its work, again and again (spec §13, gate M6).

Runs the real engine in a process of its own, on invented files in a temp folder, while a
"user" saves, changes, moves, renames and deletes files there. At random moments, also
during the start, the process is ended the hard way (``TerminateProcess``: what a crash or
the Task Manager does; it gets no chance to finish anything). Your own data, settings and
folders are never opened.

After every kill the files of the database are copied as they are, and the copy must be
sound: SQLite's full check, no broken links, no file that was stored only half, and nothing
gone that was stored at the kill before. After the last one Magnet runs undisturbed, and
then its record must be the same as the disk:

- every file is known once, at its place and with its size, and nothing else is "present";
- the files that were there on the first day are not taken for new ones;
- not one byte of the user's files is changed.

Usage::

    python scripts/kill_test.py [--rounds 40] [--files 200] [--seed 1]
"""

from __future__ import annotations

import argparse
import os
import random
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

FOLDERS = ("Desktop", "Downloads", "Pictures")
ENDINGS = ("txt", "pdf", "docx", "png", "zip", "py")
SETTLE_S = 240.0
LATEST_KILL_S = 4.0  # after the start; new files are stored after half a second


# ------------------------------------------------------------------ the engine's process


class Folders:
    def __init__(self, home: Path) -> None:
        from magnet.collectors.known_folders import KNOWN_FOLDER_IDS

        self._paths = {KNOWN_FOLDER_IDS[name.lower()]: str(home / name) for name in FOLDERS}  # type: ignore[index]

    def known_folder_path(self, folder_id: str) -> str | None:
        return self._paths.get(folder_id)


class BusyWindows:
    """Another window in front at every look."""

    def __init__(self) -> None:
        self._n = 0

    def foreground_window(self) -> int:
        self._n += 1
        return 1 + self._n % 7

    def window_title(self, hwnd: int) -> str | None:
        return f"notes {self._n} in window {hwnd} - Editor"

    def window_pid(self, hwnd: int) -> int | None:
        return hwnd

    def process_image(self, pid: int) -> str | None:
        return rf"C:\Programs\editor{pid}.exe"


class ActiveUser:
    def idle_ms(self) -> int:
        return 0

    def is_locked(self) -> bool:
        return False


def run_engine(root: Path, *, busy: bool) -> None:
    from magnet.core.config import load_settings
    from magnet.database import backups
    from magnet.database.engine import empty_wal
    from magnet.engine.engine import MagnetEngine

    threading.Thread(target=_end_with_the_test, daemon=True).start()
    settings = load_settings(
        data_dir=root / "data",
        stability_interval_s=0.2,
        watched_known_folders=[name.lower() for name in FOLDERS],
        extra_watched_folders=[],
    )
    engine = MagnetEngine(
        settings,
        window_api=BusyWindows(),
        input_api=ActiveUser(),
        folder_api=Folders(root / "home"),
        use_hooks=False,
        use_defaults=False,
        gate_tick_s=0.05,
    ).start()
    p, stop = engine.parts, root / "stop"
    if any(not f.path.is_relative_to(root) for f in p.folders):
        raise RuntimeError("this test must not look at real folders")
    (root / "ready").touch()
    if p.queue is None or p.db is None or p.collector is None:
        raise RuntimeError("the engine is not complete")
    db, turn = p.db, 0
    while not stop.exists():
        time.sleep(0.005)
        if not busy:
            continue
        turn += 1  # what Magnet does now and then, all the time
        p.collector.poll()
        if turn % 20 == 0:
            p.queue.alone(lambda: empty_wal(db), None)
        if turn % 50 == 0:
            backups.create(settings.db_path, backups.backup_dir(settings.data_dir), turn)
    engine.stop()


def _end_with_the_test() -> None:
    """Nothing is ever written there: it closes when the test is stopped halfway."""
    os.read(0, 1)  # not through sys.stdin: Python cannot end while a thread reads there
    os._exit(1)


def start_engine(root: Path, *, busy: bool = True) -> subprocess.Popen[bytes]:
    """Without the venv's starter: the kill must hit the engine itself."""
    program = getattr(sys, "_base_executable", sys.executable)
    # Magnet looks for the user's settings in LOCALAPPDATA and in MAGNET_* variables.
    env = {k: v for k, v in os.environ.items() if not k.startswith("MAGNET_")}
    env |= {"LOCALAPPDATA": str(root), "__PYVENV_LAUNCHER__": sys.executable}
    (root / "ready").unlink(missing_ok=True)
    return subprocess.Popen(  # noqa: S603 - this script
        [program, __file__, "--engine", str(root), *(["--busy"] if busy else [])],
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
    )


# ------------------------------------------------------------------ the user


@dataclass
class File:
    content: bytes
    old: bool  # was there on the first day


@dataclass
class User:
    """Changes files, and remembers what must be in them."""

    home: Path
    chance: random.Random
    files: dict[Path, File] = field(default_factory=dict)
    did: Counter[str] = field(default_factory=Counter)
    _n: int = 0

    def new_path(self) -> Path:
        self._n += 1
        folder = self.home / self.chance.choice(FOLDERS)
        if self.chance.random() < 0.3:
            folder /= f"sub{self.chance.randrange(5)}"
            folder.mkdir(exist_ok=True)
        return folder / f"file {self._n}.{self.chance.choice(ENDINGS)}"

    def save(self, *, old: bool = False) -> None:
        path, content = self.new_path(), self.chance.randbytes(self.chance.randrange(10, 9_000))
        if not old and self.chance.random() < 0.3:  # a download
            part = path.with_name(path.name + ".crdownload")
            part.write_bytes(content)
            part.rename(path)
        else:
            path.write_bytes(content)
        self.files[path] = File(content, old)

    def change(self) -> None:
        path = self._any()
        self.files[path].content += self.chance.randbytes(50)
        path.write_bytes(self.files[path].content)

    def move(self) -> None:
        path, to = self._any(), self.new_path()
        path.rename(to)
        self.files[to] = self.files.pop(path)

    def delete(self) -> None:
        path = self._any()
        path.unlink()
        del self.files[path]

    def _any(self) -> Path:
        return self.chance.choice(list(self.files))

    def work(self, stop: threading.Event) -> None:
        jobs = {self.save: 5, self.change: 2, self.move: 2, self.delete: 1}
        while not stop.wait(self.chance.uniform(0.0, 0.3)):
            job = self.chance.choices(list(jobs), list(jobs.values()))[0]
            try:
                job()
            except PermissionError:  # Magnet or a virus scanner looks at it just now
                self.did["busy"] += 1
            else:
                self.did[job.__name__] += 1


# ------------------------------------------------------------------ the checks


def look(db: Path, sql: str) -> list[tuple[Any, ...]]:
    with closing(sqlite3.connect(db, timeout=10)) as con:
        return con.execute(sql).fetchall()


HALF_STORED = {
    "a file without an event": "SELECT count(*) FROM files f WHERE NOT EXISTS "
    "(SELECT 1 FROM file_events e WHERE e.file_id = f.id)",
    "a file that the search does not know": "SELECT count(*) FROM files f WHERE NOT EXISTS "
    "(SELECT 1 FROM file_search s WHERE s.file_id = f.id)",
    "a new file without a decision": "SELECT count(*) FROM files f WHERE f.baseline = 0 "
    "AND NOT EXISTS (SELECT 1 FROM attributions a WHERE a.file_id = f.id)",
}
GROWS = {
    "events": "SELECT coalesce(max(id), 0) FROM file_events",
    "window records": "SELECT coalesce(max(id), 0) FROM context_log",
}


def after_kill(root: Path, round_: int, seen: dict[str, int]) -> list[str]:
    """What is wrong with the database as the kill left it. ``seen``: what must be there."""
    data, image = root / "data", root / "image"
    shutil.rmtree(image, ignore_errors=True)
    image.mkdir()
    for name in ("magnet.db", "magnet.db-wal"):
        if (data / name).exists():
            shutil.copyfile(data / name, image / name)
    db = image / "magnet.db"
    if not db.exists():
        return ["the database is gone"] if seen else []
    wrong = [f"check: {row[0]}" for row in look(db, "PRAGMA integrity_check") if row[0] != "ok"]
    if look(db, "PRAGMA foreign_key_check"):
        wrong.append("a link points to nothing")
    if not look(db, "SELECT 1 FROM sqlite_master WHERE name = 'files'"):
        if seen:
            wrong.append("the tables are gone")
        return [f"kill {round_}: {w}" for w in wrong]
    wrong += [what for what, sql in HALF_STORED.items() if look(db, sql)[0][0]]
    for what, sql in GROWS.items():
        now = look(db, sql)[0][0]
        if now < seen.get(what, 0):
            wrong.append(f"{seen[what] - now} stored {what} are gone")
        seen[what] = now
    return [f"kill {round_}: {w}" for w in wrong]


def compare_paths(root: Path, user: User) -> set[Path]:
    rows = look(root / "data" / "magnet.db", "SELECT current_path FROM files")
    return user.files.keys() - {Path(row[0]) for row in rows}


def compare(root: Path, user: User) -> list[str]:
    """The record against the disk, once Magnet had time to look."""
    db = root / "data" / "magnet.db"
    rows = look(db, "SELECT current_path, size, baseline FROM files WHERE status = 'present'")
    known = {Path(path): (size, bool(baseline)) for path, size, baseline in rows}
    wrong = []
    if len(known) != len(rows):
        wrong.append(f"{len(rows) - len(known)} files are known twice")
    if missing := user.files.keys() - known.keys():
        wrong.append(f"{len(missing)} files are not known, for example {min(missing).name}")
    if ghosts := known.keys() - user.files.keys():
        wrong.append(f"{len(ghosts)} files are known that are gone, like {min(ghosts).name}")
    both = [(known[p], f) for p, f in user.files.items() if p in known]
    if sizes := sum(size != len(f.content) for (size, _), f in both):
        wrong.append(f"{sizes} files with an old size")
    if new := sum(f.old and not baseline for (_, baseline), f in both):
        wrong.append(f"{new} files of the first day are taken for new ones")
    if quiet := sum(baseline and not f.old for (_, baseline), f in both):
        wrong.append(f"{quiet} new files are taken for files of the first day")
    return wrong


def damaged_files(user: User) -> list[str]:
    changed = [p for p, f in user.files.items() if not p.is_file() or p.read_bytes() != f.content]
    more = {p for p in user.home.rglob("*") if p.is_file()} - user.files.keys()
    out = [f"{len(changed)} files of the user are changed"] if changed else []
    return out + ([f"{len(more)} files appeared in the user's folders"] if more else [])


# ------------------------------------------------------------------ the test


def wait_for(path: Path, process: subprocess.Popen[bytes], seconds: float) -> None:
    end = time.monotonic() + seconds
    while not path.exists() and process.poll() is None and time.monotonic() < end:
        time.sleep(0.01)


def run(root: Path, rounds: int, files: int, seed: int) -> tuple[list[str], str]:
    chance = random.Random(seed)  # noqa: S311 - to repeat a run, not for secrets
    home = root / "home"
    for name in FOLDERS:
        (home / name).mkdir(parents=True)
    user = User(home, chance)
    for _ in range(files):
        user.save(old=True)
    wrong: list[str] = []
    seen: dict[str, int] = {}
    stop = threading.Event()
    at_start = 0
    working = threading.Thread(target=user.work, args=(stop,), daemon=True)
    try:
        for n in range(1, rounds + 1):
            engine = start_engine(root)
            if chance.random() < 0.3:
                time.sleep(chance.uniform(0.2, 2.0))  # while it starts
            else:
                wait_for(root / "ready", engine, 60)
                if working.ident is None:  # Magnet has seen the first day: it is over
                    time.sleep(0.02)
                    working.start()
                time.sleep(chance.uniform(0.0, LATEST_KILL_S))
            at_start += not (root / "ready").exists()
            if engine.poll() is not None:
                return [*wrong, f"round {n}: the engine ended by itself ({engine.returncode})"], ""
            engine.kill()
            engine.wait(60)  # Windows first ends what it reads and writes for it
            wrong += after_kill(root, n, seen)
    finally:
        stop.set()
        if working.ident is not None:
            working.join(10)

    left = len(compare_paths(root, user))
    engine = start_engine(root, busy=False)
    wait_for(root / "ready", engine, 60)
    begin = time.monotonic()
    end = begin + SETTLE_S
    while (differs := compare(root, user)) and time.monotonic() < end:
        if all("taken for" in d for d in differs):
            break  # waiting does not change that
        time.sleep(0.5)
    took = time.monotonic() - begin
    (root / "stop").touch()
    if engine.wait(60) != 0:
        wrong.append("the engine did not stop cleanly after all")
    wrong += compare(root, user) + damaged_files(user)
    did = ", ".join(f"{count} x {what}" for what, count in sorted(user.did.items()))
    return wrong, (
        f"{rounds} kills, {at_start} of them during the start\n"
        f"The user did meanwhile: {did}\n"
        f"Stored: {seen.get('events', 0):,} file events, {seen.get('window records', 0):,} "
        f"window records; {len(user.files):,} files at the end\n"
        f"The last run found {left:,} files that were not known yet, in {took:.0f} s"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="End Magnet in the middle of its work.")
    parser.add_argument("--rounds", type=int, default=40)
    parser.add_argument("--files", type=int, default=200, help="files on the first day")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--engine", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--busy", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.engine is not None:
        run_engine(args.engine, busy=args.busy)
        return 0
    begin = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="magnet-kill-", ignore_cleanup_errors=True) as folder:
        wrong, report = run(Path(folder).resolve(), args.rounds, args.files, args.seed)
    print(report)
    print(f"Took {time.monotonic() - begin:.0f} s (seed {args.seed})")
    for line in wrong:
        print(f"WRONG: {line}")
    print("FAILED" if wrong else "The database survived every kill, and the record is right.")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
