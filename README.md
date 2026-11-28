# Magnet

A local-first project memory for Windows. Magnet watches how you work, links each new file to the project it belongs to, and lets you find files by what you were doing rather than where you saved them.

> Your computer remembers what you were working on, so you don't have to.

**Status:** early development — Milestone 0 (foundation). Nothing runs yet.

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
  migrations/    Alembic migrations
  tests/         unit/, integration/, windows/ (real-monitoring, Windows only), fixtures/
  evaluation/    recordings/ (git-ignored), labels/, runs/
  scripts/       evaluate.py, label.py, replay.py
docs/
```

Setup instructions arrive with M0.4.
