"""Command-line interface.

Run as ``python -m magnet …`` (on machines with Smart App Control the ``magnet.exe``
launcher may be blocked). Uses argparse from the standard library; no extra dependency.

Exit codes: 0 success, 1 Magnet error (message on stderr), 2 usage error,
3 ``magnet status`` found a problem (engine not running or a collector down),
4 ``magnet run``: another Magnet process already holds the database.
"""

from __future__ import annotations

import argparse
import re
import sys
import threading
from collections.abc import Sequence
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import TextIO

from magnet.core.clock import SystemClock, ms_to_datetime
from magnet.core.config import Settings, load_settings
from magnet.core.errors import MagnetError
from magnet.database import backups, migrate
from magnet.database.lock import LockHeldError, WriteLock
from magnet.evaluation import snapshot_cli
from magnet.launch import EXIT_ALREADY_RUNNING
from magnet.privacy.pause import PauseControl
from magnet.projects import cli as project_cli
from magnet.search import cli as search_cli
from magnet.text.permission import prepare_restored

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_UNHEALTHY = 3


def package_version() -> str:
    try:
        return version("magnet")
    except PackageNotFoundError:  # running from a source tree without install
        return "0.0.0+unknown"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="magnet",
        description="Magnet: local-first project memory for Windows.",
    )
    parser.add_argument("--version", action="version", version=f"magnet {package_version()}")
    parser.add_argument(
        "--config",
        type=Path,
        metavar="FILE",
        help="settings file (default: MAGNET_CONFIG_FILE or <data dir>/settings.toml)",
    )
    commands = parser.add_subparsers(dest="command", metavar="COMMAND")

    db = commands.add_parser("db", help="database commands")
    db_commands = db.add_subparsers(dest="db_command", metavar="ACTION")
    db_commands.add_parser("upgrade", help="create the database if needed and migrate it")
    db_commands.add_parser("current", help="show the schema revision")
    db_commands.add_parser("backups", help="list the daily copies of the database")
    restore = db_commands.add_parser("restore", help="go back to a copy (exit Magnet first)")
    restore.add_argument("day", nargs="?", help="for example 2026-12-23 (default: the newest)")

    pause = commands.add_parser("pause", help="pause recording (until resumed, or --for)")
    pause.add_argument(
        "--for",
        dest="duration",
        type=parse_duration,
        metavar="DURATION",
        help="pause for a while, e.g. 30m, 1h, 1h30m, 90s (max 7 days)",
    )
    commands.add_parser("resume", help="resume recording")
    project_cli.add_parser(commands)
    search_cli.add_parser(commands)
    snapshot_cli.add_parser(commands)
    re_ = commands.add_parser(
        "reattribute", help="decide again the files nobody reviewed (after an engine change)"
    )
    re_.add_argument("--all", action="store_true", help="also those decided by this engine")
    re_.add_argument("--dry-run", action="store_true", help="only count what would change")
    commands.add_parser("run", help="run the engine in this window until Ctrl+C")
    remove = commands.add_parser("uninstall", help="remove the installed Magnet, not your data")
    remove.add_argument("--yes", action="store_true", help="do not ask")
    start = commands.add_parser("autostart", help="start Magnet when you sign in to Windows")
    start.add_argument("set_to", nargs="?", choices=("on", "off"), help="default: show it")
    status = commands.add_parser(
        "status", help="engine and collector health (exit code 3 if something is wrong)"
    )
    status.add_argument("--json", action="store_true", help="machine-readable output")
    open_ = commands.add_parser("open", help="open Magnet in your browser (it must be running)")
    open_.add_argument("--no-browser", action="store_true", help="only print the link")
    view = commands.add_parser("view", help="open the read-only local viewer in your browser")
    view.add_argument("--no-browser", action="store_true", help="only print the link")
    return parser


def _run(settings: Settings, out: TextIO) -> int:
    from magnet.app import run
    from magnet.core.logging import setup_logging

    setup_logging(settings)
    stop = threading.Event()
    _stop_on_break(stop)
    print(f"Magnet engine starting (data: {settings.data_dir}). Press Ctrl+C to stop.", file=out)
    run(settings, stop)
    print("Magnet engine stopped.", file=out)
    return EXIT_OK


def _stop_on_break(stop: threading.Event) -> None:
    """Ctrl+Break (another process's CTRL_BREAK_EVENT) stops the engine cleanly.

    Without a handler Windows ends the process at once — no clean-stop marker, lock
    file left behind. Used by scripts/footprint.py.
    """
    import signal

    sigbreak = getattr(signal, "SIGBREAK", None)
    if sigbreak is not None:
        signal.signal(sigbreak, lambda *_: stop.set())


_DURATION = re.compile(r"(?:(\d+)d)?(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?")
MAX_PAUSE_MS = 7 * 24 * 3600 * 1000


def parse_duration(text: str) -> int:
    """'1h30m' -> milliseconds. Raises argparse.ArgumentTypeError on bad input."""
    match = _DURATION.fullmatch(text.strip().lower())
    if not text.strip() or match is None or not any(match.groups()):
        raise argparse.ArgumentTypeError(f"invalid duration {text!r} (examples: 30m, 1h, 1h30m)")
    d, h, m, s = (int(g) if g else 0 for g in match.groups())
    ms = (((d * 24 + h) * 60 + m) * 60 + s) * 1000
    if ms <= 0:
        raise argparse.ArgumentTypeError("duration must be more than zero")
    if ms > MAX_PAUSE_MS:
        raise argparse.ArgumentTypeError("duration must be at most 7 days; omit --for instead")
    return ms


def _local_time(ms: int) -> str:
    return ms_to_datetime(ms).astimezone().strftime("%Y-%m-%d %H:%M")


def _pause(settings: Settings, out: TextIO, duration_ms: int | None) -> int:
    status = PauseControl(settings.data_dir, SystemClock()).pause(duration_ms)
    if status.until is None:
        print("Recording paused until you run: magnet resume", file=out)
    else:
        print(f"Recording paused until {_local_time(status.until)}", file=out)
    return EXIT_OK


def _resume(settings: Settings, out: TextIO) -> int:
    was_paused = PauseControl(settings.data_dir, SystemClock()).resume()
    print("Recording resumed" if was_paused else "Recording was not paused", file=out)
    return EXIT_OK


def _status(settings: Settings, out: TextIO, as_json: bool) -> int:
    import json

    from magnet.engine.status_report import build_report, format_report

    report = build_report(settings, SystemClock())
    if as_json:
        print(json.dumps(report.to_json(), ensure_ascii=False, indent=2), file=out)
    else:
        print(format_report(report), file=out)
    return EXIT_OK if report.ok else EXIT_UNHEALTHY


def _reattribute(settings: Settings, out: TextIO, *, everything: bool, dry_run: bool) -> int:
    from dataclasses import asdict

    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from magnet.attribution.decision import MagnetEngine
    from magnet.engine import commands
    from magnet.engine.gate import ro_urls
    from magnet.engine.inputs import attribution_settings
    from magnet.engine.reattribute import reattribute

    idle_ms = settings.idle_threshold_s * 1000
    thresholds = attribution_settings(settings)
    if not settings.db_path.exists():
        print("No database yet: nothing to decide again.", file=out)
        return EXIT_OK
    if migrate.current_revision(settings.db_path) != migrate.head_revision():
        print("The database is older than this Magnet: restart the engine first.", file=out)
        return EXIT_ERROR
    if dry_run:
        db = create_engine(ro_urls(settings)[1])
        try:
            with Session(db) as session:
                s = reattribute(
                    session,
                    MagnetEngine(),
                    idle_threshold_ms=idle_ms,
                    now_ms=SystemClock().now_ms(),
                    everything=everything,
                    write=False,
                    settings=thresholds,
                )
        finally:
            db.dispose()
        print(
            f"{s.considered} unreviewed decisions looked at: {s.changed} would change, "
            f"{s.unchanged} would stay, {s.failed} could not be rebuilt.",
            file=out,
        )
        for (old, new), n in sorted(s.moves.items()):
            print(f"  {old} -> {new}: {n}", file=out)
        return EXIT_OK
    changed = commands.submit(
        settings,
        SystemClock(),
        "reattribute",
        {"everything": everything, "idle_threshold_ms": idle_ms, "settings": asdict(thresholds)},
        needs_revision=migrate.head_revision(),
    )
    print(
        f"{changed} decisions decided again (stored as new rows; the old ones are kept).", file=out
    )
    return EXIT_OK


def _view(settings: Settings, out: TextIO, open_browser: bool) -> int:
    import webbrowser

    from magnet.api.viewer import Viewer

    viewer = Viewer(settings)
    print(f"Magnet viewer (read-only, this PC only): {viewer.url}", file=out)
    print("Press Ctrl+C to close it. Recording is not affected.", file=out)
    thread = viewer.serve_in_thread()
    if open_browser:
        webbrowser.open(viewer.url)
    try:
        while thread.is_alive():
            thread.join(1.0)
    except KeyboardInterrupt:
        pass
    finally:
        viewer.close()
    return EXIT_OK


def _open(settings: Settings, out: TextIO, open_browser: bool) -> int:
    import webbrowser

    from magnet.api.security import Keys, load_secret
    from magnet.api.server import link
    from magnet.engine import health
    from magnet.engine.status_report import build_report

    clock = SystemClock()
    web = ((health.read_status(settings.data_dir) or {}).get("components") or {}).get("web") or {}
    if build_report(settings, clock).state != "running" or not web.get("alive"):
        raise MagnetError("Magnet's web page is not running (start Magnet, or see: magnet status)")
    url = link(int(web["port"]), Keys(load_secret(settings.data_dir), clock))
    if open_browser:
        webbrowser.open(url)
        print("Magnet is opening in your browser.", file=out)
    else:
        print(f"This link works once, for a minute: {url}", file=out)
    return EXIT_OK


def _autostart(out: TextIO, set_to: str | None) -> int:
    from magnet.desktop import autostart

    match set_to:
        case "on":
            found = autostart.turn_on()
        case "off":
            found = autostart.turn_off()
        case _:
            found = autostart.state()
    texts = {
        autostart.Autostart.ON: "Magnet starts when you sign in.",
        autostart.Autostart.OFF: "Magnet does not start when you sign in.",
        autostart.Autostart.BLOCKED: "Magnet does not start when you sign in: this is turned "
        "off in Windows. You can turn it on there, in Settings, Apps, Startup.",
    }
    print(texts[found], file=out)
    return EXIT_OK


def _uninstall(out: TextIO, *, sure: bool) -> int:
    from magnet import install

    if not sure:
        print("This removes Magnet, but not what it recorded.", file=out)
        if input("Type yes to go on: ").strip().lower() != "yes":
            print("Nothing was changed.", file=out)
            return EXIT_ERROR
    install.uninstall(install.places(), lambda text: print(text, file=out))
    return EXIT_OK


def _db_upgrade(settings: Settings, out: TextIO) -> int:
    # Writes the database, so it needs the write lock (architecture D6).
    with WriteLock(settings.data_dir):
        folder, now = backups.backup_dir(settings.data_dir), SystemClock().now_ms()
        backups.finish_restore(settings.db_path, folder, now)
        before = migrate.current_revision(settings.db_path)
        backups.before_upgrade(settings.db_path, folder, now)
        after = migrate.upgrade(settings.db_path)
    if before == after:
        print(f"Database already at revision {after}: {settings.db_path}", file=out)
    else:
        print(f"Database migrated {before or 'empty'} -> {after}: {settings.db_path}", file=out)
    return EXIT_OK


def _db_current(settings: Settings, out: TextIO) -> int:
    if not settings.db_path.exists():
        print(f"No database yet at {settings.db_path} (run: magnet db upgrade)", file=out)
        return EXIT_OK
    current = migrate.current_revision(settings.db_path)
    head = migrate.head_revision()
    state = "up to date" if current == head else f"behind head {head}"
    print(f"Revision {current or 'none'} ({state}): {settings.db_path}", file=out)
    return EXIT_OK


def _db_backups(settings: Settings, out: TextIO) -> int:
    folder = backups.backup_dir(settings.data_dir)
    found = backups.backups(folder)
    if not found:
        print(f"No backup yet in {folder} (Magnet makes one each day it runs)", file=out)
        return EXIT_OK
    print(f"Backups in {folder}, newest first:", file=out)
    for backup in reversed(found):
        print(f"  {backup.day}  {backup.size / 1e6:,.1f} MB", file=out)
    print("To go back to one: exit Magnet, then: magnet db restore DAY", file=out)
    return EXIT_OK


def _db_restore(settings: Settings, out: TextIO, day: str | None) -> int:
    folder = backups.backup_dir(settings.data_dir)
    with WriteLock(settings.data_dir):
        backup = backups.find(folder, day)
        now = SystemClock().now_ms()
        aside = backups.restore(settings.db_path, folder, backup, now, prepare_restored)
    print(f"The database of {backup.day} is back. What Magnet recorded later is gone,", file=out)
    print("but it finds new files again when it starts. Start Magnet now.", file=out)
    print(
        "Reading the text in files is off in all folders: turn it on again in Settings.", file=out
    )
    if aside is not None:
        print(f"The database until now is kept for {backups.KEEP} days: {aside}", file=out)
    return EXIT_OK


def main(
    argv: Sequence[str] | None = None,
    out: TextIO | None = None,
    err: TextIO | None = None,
) -> int:
    out = out or sys.stdout
    err = err or sys.stderr
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command is None:
        parser.print_help(out)
        return EXIT_OK
    if args.command == "db" and args.db_command is None:
        print("usage: magnet db {upgrade,current,backups,restore}", file=err)
        return 2

    try:
        settings = load_settings(config_file=args.config)
        if args.command == "db":
            if args.db_command == "restore":
                return _db_restore(settings, out, args.day)
            handlers = {"upgrade": _db_upgrade, "current": _db_current, "backups": _db_backups}
            return handlers[args.db_command](settings, out)
        if args.command == "pause":
            return _pause(settings, out, args.duration)
        if args.command == "project":
            return project_cli.run(args, settings, out)
        if args.command == "search":
            return search_cli.run(args, settings, out)
        if args.command == "eval":
            return snapshot_cli.run(args, settings, out)
        if args.command == "resume":
            return _resume(settings, out)
        if args.command == "run":
            try:
                return _run(settings, out)
            except LockHeldError as exc:
                print(f"error: {exc}", file=err)
                return EXIT_ALREADY_RUNNING
        if args.command == "reattribute":
            return _reattribute(settings, out, everything=args.all, dry_run=args.dry_run)
        if args.command == "uninstall":
            return _uninstall(out, sure=args.yes)
        if args.command == "autostart":
            return _autostart(out, args.set_to)
        if args.command == "open":
            return _open(settings, out, not args.no_browser)
        if args.command == "view":
            return _view(settings, out, not args.no_browser)
        if args.command == "status":
            return _status(settings, out, args.json)
    except MagnetError as exc:
        print(f"error: {exc}", file=err)
        return EXIT_ERROR
    raise AssertionError(f"unhandled command {args.command!r}")  # pragma: no cover


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
