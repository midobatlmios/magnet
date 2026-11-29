"""GATE M1 / M1.25 report for the 7-day real run (checks in ``magnet/engine/gate.py``).

Read-only: opens magnet.db with ``mode=ro`` and takes no lock, so it is safe while
the engine is recording. Prints counts only: no titles, no file names.

Usage::

    python scripts/gate_report.py [--json]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from magnet.core.config import load_settings
from magnet.engine.gate import full_report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    settings = load_settings()
    if not settings.db_path.exists():
        print("no database yet: the engine has not run")
        return 1
    report: dict[str, Any] = full_report(settings)
    if args.json:
        print(json.dumps(report, indent=2))
        return 0
    for k, v in report.items():
        print(f"{k:18} {v}")
    f = report["footprint"]
    cpu = f.get("cpu_core_pct")
    print(
        f"\nCPU {'PASS' if cpu is not None and cpu < 2 else 'FAIL/none'} ({cpu} % of a core) - "
        f"memory {'PASS' if f['peak_working_set_mb'] < 150 else 'FAIL'} - "
        f"exclusions {'PASS' if report['exclusion_leaks'] == 0 else 'FAIL'}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
