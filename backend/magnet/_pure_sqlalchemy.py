"""Load SQLAlchemy's pure-Python modules instead of its compiled ones (D19).

Smart App Control sometimes blocks SQLAlchemy's unsigned ``*_cy.*.pyd`` files; the
import then fails and the engine never starts (30 Nov and 2 Dec 2026, during the
7-day run). Each of them ships next to an equivalent ``.py``, which Python ignores
while the ``.pyd`` exists. This finder picks the ``.py``. Done at import time rather
than at install time, so reinstalling or upgrading SQLAlchemy cannot undo it.

Standard library only: it runs before every other import.
"""

from __future__ import annotations

import sys
from collections.abc import Sequence
from importlib.abc import MetaPathFinder
from importlib.machinery import ModuleSpec
from importlib.util import spec_from_file_location
from pathlib import Path
from types import ModuleType


class PureSqlalchemyFinder(MetaPathFinder):
    def find_spec(
        self,
        fullname: str,
        path: Sequence[str] | None,
        target: ModuleType | None = None,
    ) -> ModuleSpec | None:
        if not (fullname.startswith("sqlalchemy.") and fullname.endswith("_cy")):
            return None
        for folder in path or ():
            source = Path(folder) / f"{fullname.rpartition('.')[2]}.py"
            if source.is_file():
                return spec_from_file_location(fullname, source)
        return None  # layout changed: normal import


def install() -> None:
    if not any(isinstance(f, PureSqlalchemyFinder) for f in sys.meta_path):
        sys.meta_path.insert(0, PureSqlalchemyFinder())
