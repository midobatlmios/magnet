"""M4.7: searches stay fast (spec §7).

The target itself (100,000 files, under 200 ms) is checked with ``scripts/search_speed.py``,
which needs about a minute. Every test run does the same with 20,000 files and the same
limit. That leaves room for a slow or busy PC, and still fails when a search compares every
file with everything else: the first version of ``project:`` took 2.2 s on 100,000 files.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "search_speed.py"


@pytest.mark.slow
def test_every_kind_of_search_is_fast() -> None:
    done = subprocess.run(
        [sys.executable, str(SCRIPT), "--files", "20000", "--runs", "3"],
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "searches, all under 200 ms" in done.stdout
