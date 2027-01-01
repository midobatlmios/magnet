"""Run every check CI runs, locally, in the same order.

Usage (from ``backend/``)::

    .\\.venv\\Scripts\\python.exe scripts\\check.py            # all checks
    .\\.venv\\Scripts\\python.exe scripts\\check.py --fast     # skip coverage
    .\\.venv\\Scripts\\python.exe scripts\\check.py --no-windows  # like CI on other OSes

Every tool runs as ``python -m …`` because Smart App Control blocks the unsigned
``.venv\\Scripts\\*.exe`` launchers on the dev machine (architecture.md D13).

Coverage rule (spec §17): at least 80% in attribution/, files/ and database/,
plus privacy/ and text/ (a privacy bug leaks data).
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
PY = sys.executable
COVERAGE_MIN = 80
COVERAGE_PACKAGES = [
    "magnet/attribution/*",
    "magnet/files/*",
    "magnet/database/*",
    "magnet/privacy/*",  # not in spec §17, but a privacy bug leaks data
    "magnet/text/*",  # the same
]

LINT_IMPORTS = (
    "import sys; from importlinter.cli import lint_imports_command; "
    "sys.exit(lint_imports_command())"
)


def steps(fast: bool, no_windows: bool) -> list[tuple[str, list[str]]]:
    pytest_cmd = [PY, "-m", "pytest", "-q"]
    if no_windows:
        pytest_cmd += ["-m", "not windows"]
    if not fast:
        pytest_cmd += ["--cov", "--cov-report=term", "--cov-report=xml"]
    result = [
        ("ruff lint", [PY, "-m", "ruff", "check", "."]),
        ("ruff format", [PY, "-m", "ruff", "format", "--check", "."]),
        ("mypy", [PY, "-m", "mypy", "magnet", "tests", "scripts"]),
        ("import contracts", [PY, "-c", LINT_IMPORTS]),
        # Models-vs-migrations drift is checked inside pytest (test_models_match_migrations)
        # against a temp database, so no step here touches the real data folder.
        ("pytest", pytest_cmd),
    ]
    if not fast:
        result.append(
            (
                f"coverage >= {COVERAGE_MIN}% (attribution, files, database, privacy, text)",
                [
                    PY,
                    "-m",
                    "coverage",
                    "report",
                    f"--fail-under={COVERAGE_MIN}",
                    "--include",
                    ",".join(COVERAGE_PACKAGES),
                ],
            )
        )
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--fast", action="store_true", help="skip coverage")
    parser.add_argument("--no-windows", action="store_true", help="skip windows-marked tests")
    args = parser.parse_args()

    failed: list[str] = []
    for name, cmd in steps(args.fast, args.no_windows):
        print(f"\n=== {name} ===", flush=True)
        start = time.monotonic()
        code = subprocess.run(cmd, cwd=BACKEND, check=False).returncode  # noqa: S603
        status = "ok" if code == 0 else f"FAILED (exit {code})"
        print(f"--- {name}: {status} in {time.monotonic() - start:.1f}s", flush=True)
        if code != 0:
            failed.append(name)

    print("\n" + ("All checks passed." if not failed else f"Failed: {', '.join(failed)}"))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
