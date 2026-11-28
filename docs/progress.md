# Magnet — Progress Log

One entry per finished task (spec §19 step 5). Newest at the top.
Never claim a feature works without a test that shows it.

**Current position:** M0.1–M0.4, M0.9 done
**Next up:** M0.5 — Core: config, logging, clock, errors

---

## Entry template

```
### YYYY-MM-DD — <task id> <task name>
- Built:
- Files changed:
- Tests run + results:
- Gate status: n/a | passed | failed (why)
- Known limits:
- Next:
```

---

### 2026-11-28 — M0.4 Python project
- Built: Python 3.12.10 installed via `py install 3.12` (alongside 3.15); `backend/.venv`; `backend/pyproject.toml` (hatchling, runtime deps pydantic-settings / SQLAlchemy / Alembic, dev deps pytest / pytest-cov / hypothesis / ruff / mypy / import-linter, each with a reason); ruff config; mypy standard mode + strict flags on `attribution/` and `database/`; import-linter contract "attribution is pure"; `.gitattributes` (LF in repo); README setup section.
- Resolved versions: alembic 1.20.1, hypothesis 6.170.23, import-linter 2.17, mypy 2.4.1, pydantic 2.14.4, pydantic-settings 2.16.3, pytest 9.2.0, pytest-cov 7.1.0, ruff 0.17.6, SQLAlchemy 2.1.9.
- Files changed: backend/pyproject.toml, .gitattributes, README.md, backend/magnet/attribution/__init__.py, backend/magnet/collectors/__init__.py, docs/*
- Tests run: `pip install -e ".[dev]"` OK · `ruff check .` all passed · `ruff format --check .` 18 files formatted · `mypy` no issues in 19 files · import-linter 1 contract kept · `import magnet` OK.
- Gate status: n/a
- Known limits:
  - **Smart App Control blocks unsigned `.venv\Scripts\*.exe` launchers** (lint-imports.exe blocked, mypy.exe misbehaved). Always run tools as `python -m …`. This will matter again for the PyInstaller build (M6.8) — an unsigned build may be blocked on this machine.
  - mypy notes `magnet.attribution.*` override unused until submodules exist; harmless.
  - The `magnet` console script is not declared yet; it comes with the CLI in M0.7.
- Next: M0.5 — core config, logging, clock, errors.

### 2026-11-28 — M0.3 Repo skeleton
- Built: git repository (branch `main`), folder tree per spec §18, one `__init__.py` per package with a docstring stating its boundary, stub `cli.py` / `main.py`, `.gitkeep` in empty folders, `.gitignore`, `README.md`.
- Files changed: .gitignore, README.md, backend/** (skeleton), docs/roadmap.md, docs/progress.md
- Tests run: `find backend` listing compared against spec §18; `git status` clean after the first commit.
- Gate status: n/a
- Known limits: `backend/evaluation/recordings/` is git-ignored and created at runtime. Spec .docx is committed as the source of truth.
- Next: M0.4 — install Python 3.12, pyproject.toml, venv, ruff + mypy.

### 2026-11-28 — M0.2 Architecture review (+ M0.9)
- Built: `docs/architecture.md` — processes/threads, module boundaries, file data flow, Windows integration points, schema changes, decisions D1–D10, risks.
- Files changed: docs/architecture.md, docs/roadmap.md (M1.1, M1.2, M1.9, M1.22, new M2.0a/M2.0b/M2.4b, M2.1, M2.4, M3.1, M3.4, M3.12), docs/progress.md
- Tests run: none (design only).
- Gate status: n/a
- User decisions: recursive watching incl. project folders (D1); frozen eval snapshot instead of longer retention (D2); basic registry moved to M2 (D3).
- Claude decisions: separate metrics for in-project files (D1a), burst batching (D1b), retention also scrubs explanations/FTS (D2a), pure window→project resolution (D4), no future reviews in replay (D5), API inside engine + CLI lock (D6), launcher process (D7), CLI uses localhost API (D8).
- Known limits: .lnk parsing approach, JetBrains title formats, Firefox reader — settled in their tasks.
- Next: M0.3 — Repo skeleton.

### 2026-11-28 — M0.1 Confirm environment
- Built: `docs/environment.md` (machine checks + user answers + resolved spec §21 open questions).
- Files changed: docs/environment.md, docs/roadmap.md (M0.4, M1.3, M1.8, M1.16, M1.20, new M1.20b, M3.2, M3.6), docs/progress.md
- Tests run: machine detection via PowerShell (OS, admin, Python, Git, known folders, browsers, VS Code title setting, Desktop project markers).
- Gate status: n/a
- Key findings: only Python 3.15 present → install 3.12 in M0.4; Firefox is the main download browser → verify its Zone.Identifier in M1.16; Desktop is both project root and watched folder; a project path contains "é".
- Known limits: no projects without folders were named; may come up later.
- Next: M0.2 — Architecture review.

### 2026-11-28 — Roadmap created
- Built: `docs/roadmap.md` (spec v2.1 split into bite-sized tasks), this log.
- Files changed: docs/roadmap.md, docs/progress.md
- Tests run: none (no code yet)
- Next: M0.1 — ask the environment questions.
