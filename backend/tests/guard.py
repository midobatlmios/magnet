"""M6.9: in every test, Magnet's code may touch only its own files (spec §2.4).

Python reports each file that is opened, renamed or deleted to an audit hook. If the code
that did it belongs to Magnet, the file must be one that ``OWN`` names for that module.
Anything else is a user's file and fails the test. Opening one with Python's ``open()`` is
wrong too, even for reading: until it is closed, no other program can rename or delete it.

Not seen from here: other processes, and calls that go straight to Windows. For those there
is ``tests/integration/test_no_user_file_changed.py``.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

import magnet

_MAGNET = os.path.normcase(Path(magnet.__file__).resolve().parent) + os.sep
_TESTS = os.path.normcase(Path(__file__).resolve().parent) + os.sep
# Read by Python itself: modules when they are imported, source lines for a traceback.
_PYTHON = tuple(os.path.normcase(p) + os.sep for p in (sys.prefix, sys.base_prefix))
_HELPERS = {"core/files.py"}  # does what its caller wants

_WRITES = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
_CHANGES = {
    "os.remove", "os.rename", "os.utime", "os.chmod", "os.truncate", "os.link", "os.symlink",
    "os.mkdir", "os.rmdir",
}  # fmt: skip

# Who may touch what: the end of the path, in small letters. A module that is not here may
# touch nothing, and that is the point: all that look at the user's files are missing.
_ALSO = r"(-wal|-shm|-journal)?"  # what SQLite keeps beside a database
_DB = rf"/magnet\.db{_ALSO}"
OWN = {
    "api/security.py": r"/web_secret",
    "core/config.py": r"\.toml(\.\d+\.tmp)?",  # the settings; any name is possible (--config)
    "core/logging.py": r"/logs/magnet\.log(\.\d+)?",
    "core/settings_file.py": r"/settings\.toml(\.\d+\.tmp)?",
    "database/backups.py": rf"{_DB}(\.copying|\.restoring)?|/replaced-[^/]+"
    rf"|/magnet-[\d-]+\.(db|tmp){_ALSO}",
    "database/engine.py": _DB,
    "database/lock.py": r"\.lock",
    "desktop/autostart.py": r"/startup/magnet engine\.lnk",
    "desktop/icon.py": r"/temp/tmp\w+\.ico",  # pystray hands the picture to Windows as a file
    "engine/commands.py": r"/commands/[^/]+",
    "engine/engine.py": r"/footprint\.jsonl",
    "engine/health.py": r"/status\.json(\.tmp)?",
    "evaluation/evaluate.py": r"/\d{8}-\d{6}_[^/]+\.json",
    "evaluation/fixtures.py": r"\.toml",  # scenarios of Magnet's own
    "evaluation/guard.py": r"/(accepted\.json|attribution\.toml)",
    "evaluation/labels.py": r"/(labels|skip_folders)\.(json|tmp|txt)",
    "evaluation/snapshots.py": rf"/\d{{8}}-\d{{6}}\.(db|tmp){_ALSO}",
    "install.py": r"/programs[^/]*/magnet(\.new|\.old)?(/.*)?|/magnet\.lnk"
    r"|/(release|status)\.json|/nul",
    "launch.py": r"/(startup|crash)\.log",
    "text/finding.py": r"/text\.db",  # opened to read only
    "text/permission.py": rf"{_DB}(\.copying{_ALSO})?",  # a backup before it is used
    "text/process.py": r"/nul",
    "text/store.py": r"/text\.db(-journal)?",
    "privacy/pause.py": r"/pause\.json(\.\d+\.\d+\.tmp)?",
}
_LOG = re.compile(r"/logs/magnet\.log(\.\d+)?$")  # written by whoever logs a line


class Guard:
    def __init__(self) -> None:
        self.found: list[str] = []

    def listen(self, event: str, args: tuple[object, ...]) -> None:
        if event == "open":
            path, _, flags = args
            writes = isinstance(flags, int) and bool(flags & _WRITES)
            self._check("write" if writes else "open without sharing", path)
        elif event in _CHANGES:
            self._check(event, args[0])
            if event == "os.rename":
                self._check("replace", args[1])

    def _check(self, what: str, path: object) -> None:
        if isinstance(path, bytes):
            path = os.fsdecode(path)
        if not isinstance(path, str | os.PathLike):
            return  # a file that is open already, by its number
        who = _who()
        if who is None:
            return
        key = os.path.normcase(os.path.abspath(path))  # noqa: PTH100 - follows no link
        if what == "open without sharing" and key.startswith((_MAGNET, _TESTS, *_PYTHON)):
            return
        name = key.replace("\\", "/")
        own = OWN.get(who)
        if what == "os.mkdir" and own is not None:
            return  # the folder for its own file
        if not _LOG.search(name) and (own is None or not re.search(f"(?:{own})$", name)):
            self.found.append(f"{what}: {name} (by {who})")


def _who() -> str | None:
    """The module of Magnet that wants this; None if a test does it, or nobody of ours."""
    frame = sys._getframe(3)
    while frame is not None:
        name = os.path.normcase(frame.f_code.co_filename)
        if name.startswith(_TESTS):
            return None
        if name.startswith(_MAGNET):
            who = name.removeprefix(_MAGNET).replace("\\", "/")
            if who not in _HELPERS:
                return who
        frame = frame.f_back  # type: ignore[assignment]
    return None


guard = Guard()
