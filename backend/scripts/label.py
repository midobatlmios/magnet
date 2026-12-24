"""Say which project each recorded file belongs to (spec §11.3, roadmap M2.2).

Read-only toward Magnet's database; safe while the engine is recording. Every answer is
saved at once to ``evaluation/labels/labels.json``, so you can stop at any time and
continue later: files already answered are not asked again.

Usage::

    python scripts/label.py                       # answer the remaining files
    python scripts/label.py --stats               # only show the counts
    python scripts/label.py --skip-folder FOLDER  # never ask about files in this folder
    python scripts/label.py --redo                # go through answered files again
    python scripts/label.py --doubtful            # only "no project" answers Magnet doubts
"""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from magnet.evaluation.label_cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(BACKEND / "evaluation" / "labels", __doc__ or ""))
