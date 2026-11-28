"""Command-line interface.

Run as ``python -m magnet …`` (on machines with Smart App Control the ``magnet.exe``
launcher may be blocked). Uses argparse from the standard library; no extra dependency.

Exit codes: 0 success, 1 Magnet error (message on stderr), 2 usage error.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import TextIO

from magnet.core.config import Settings, load_settings
from magnet.core.errors import MagnetError
from magnet.database import migrate
from magnet.database.lock import WriteLock

EXIT_OK = 0
EXIT_ERROR = 1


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
    return parser


def _db_upgrade(settings: Settings, out: TextIO) -> int:
    # Writes the database, so it needs the write lock (architecture D6).
    with WriteLock(settings.data_dir):
        before = migrate.current_revision(settings.db_path)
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
        print("usage: magnet db {upgrade,current}", file=err)
        return 2

    try:
        settings = load_settings(config_file=args.config)
        if args.command == "db":
            handler = {"upgrade": _db_upgrade, "current": _db_current}[args.db_command]
            return handler(settings, out)
    except MagnetError as exc:
        print(f"error: {exc}", file=err)
        return EXIT_ERROR
    raise AssertionError(f"unhandled command {args.command!r}")  # pragma: no cover


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
