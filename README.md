# Magnet

A local-first project memory for Windows. Magnet watches how you work, links each new file to the project it belongs to, and lets you find files by what you were doing rather than where you saved them.

> Your computer remembers what you were working on, so you don't have to.

**Status:** in development. Milestones 0 to 5 are built: recording, linking files to projects, search, and the local web page with its tray icon. Next is Milestone 6 (reliability and release). Start it with `python -m magnet run`, open it with `python -m magnet open`. `python -m magnet autostart on` starts it when you sign in.

## Principles (short)

- Local only: no network calls, no cloud, no telemetry.
- Read-only toward your files: never moves, renames, deletes or locks them.
- Honest uncertainty: unclear files go to an inbox instead of being guessed.
- Every automatic decision is explainable and replayable.

## Docs

| File | What |
|---|---|
| `Magnet — Master Development Specification v2.1.docx` | Full specification (source of truth) |
| [docs/architecture.md](docs/architecture.md) | Architecture and decisions that refine the spec |
| [docs/environment.md](docs/environment.md) | Target machine and setup answers |
| [docs/roadmap.md](docs/roadmap.md) | Bite-sized task list per milestone |
| [docs/progress.md](docs/progress.md) | What has been built and tested so far |

## Layout

```
backend/
  magnet/        application package (one sub-package per module, see architecture.md)
  magnet/database/migrations/  Alembic migrations (shipped in the package)
  tests/         unit/, integration/, windows/ (real-monitoring, Windows only), fixtures/
  evaluation/    recordings/ (git-ignored), labels/, runs/
  scripts/       evaluate.py, label.py, replay.py, kill_test.py, build_release.py
docs/
```

## Install

```powershell
cd backend
.\.venv\Scripts\python.exe scripts\build_release.py
```

This makes `backend/dist/Magnet-<version>`. Start `Install Magnet.cmd` in it with a double
click. No administrator rights are needed, and nothing is downloaded. Starting it again with
a newer build is the update. To remove Magnet: Windows Settings, Apps, Installed apps (or
`magnet uninstall`). What Magnet recorded stays in `%LOCALAPPDATA%\Magnet` in both cases.

## Setup (development)

Requires Python 3.12 (`py install 3.12` with the Python install manager).

```powershell
cd backend
py -V:3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

Checks: one command runs everything CI runs (ruff, mypy, import contracts,
pytest, coverage ≥ 80% in attribution/files/database):

```powershell
.\.venv\Scripts\python.exe scripts\check.py          # add --fast to skip coverage
```

Always run tools as `python -m …` (e.g. `python -m pytest`, `python -m magnet db upgrade`).
Windows Smart App Control on the dev machine blocks the unsigned `.exe` launchers
that pip puts in `.venv\Scripts` (see docs/architecture.md D13).
