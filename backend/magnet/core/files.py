"""Replacing small files that another thread or program may be reading.

Windows refuses to replace or delete a file while somebody has it open, even for the
instant of a read. The web page reads ``status.json`` and ``pause.json`` often, so the
writers wait for that instant to pass instead of failing.
"""

from __future__ import annotations

import time
from collections.abc import Callable

TRIES = 20
WAIT_S = 0.02


def when_free[T](action: Callable[[], T]) -> T:
    """Do ``action``; try again for a moment while the file is in use."""
    for _ in range(TRIES - 1):
        try:
            return action()
        except PermissionError:
            time.sleep(WAIT_S)
    return action()
