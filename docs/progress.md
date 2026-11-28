# Magnet — Progress Log

One entry per finished task (spec §19 step 5). Newest at the top.
Never claim a feature works without a test that shows it.

**Current position:** ✅ M0 complete, gate passed (awaiting user sign-off)
**Next up:** M1.1 — Observation tables migration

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

### 2026-11-28 — 🚪 GATE M0
- Method: `git clone` of commit 08d2d01 into `%TEMP%\magnet-gate-m0` (no ignored or untracked files carried over), then the README setup steps only.
- Results:
  - Install: `py -V:3.12 -m venv .venv` + `pip install -e ".[dev]"` → exit 0, Python 3.12.10, `magnet` imported from the clone.
  - CI checks: `python scripts\check.py` → all 6 steps ok, **48 passed**, coverage 95% total / 88% guarded (≥ 80% required). CI variant `--no-windows` → ok.
  - One command: `python -m magnet db upgrade` (scratch `MAGNET_DATA_DIR`) → "empty -> 0001", exit 0; `db current` → "Revision 0001 (up to date)"; DB inspected: tables `alembic_version`, `engine_state`, `settings`; journal_mode `wal`.
  - Clone working tree still clean after the run; real `%LOCALAPPDATA%\Magnet` never created. Temp clone deleted.
- Gate status: **passed locally.** Caveat: "passes CI" was checked by running the CI script on a fresh clone, not on GitHub — the repo has no remote. The first push must produce a green Actions run.
- Next: user sign-off, then M1.1.

### 2026-11-28 — M0.8 pytest + CI (+ Smart App Control docs)
- Built:
  - pytest config in pyproject: testpaths, `--strict-markers`, `--strict-config`, warnings are errors, `xfail_strict`; markers `windows` (auto-skipped off Windows via conftest hook) and `slow`.
  - coverage config: source `magnet`, branch coverage.
  - `backend/scripts/check.py` — runs ruff lint, ruff format, mypy (magnet, tests, scripts), import contracts, pytest with coverage, then **fails if coverage of attribution/ + files/ + database/ < 80%** (spec §17). `--fast` skips coverage; `--no-windows` skips windows-marked tests. All tools via `python -m` (D13).
  - `.github/workflows/ci.yml` — windows-latest, Python 3.12, `pip install -e ".[dev]"`, `python scripts/check.py --no-windows`, uploads coverage.xml.
  - Smart App Control recorded: architecture.md D13 + risk row, environment.md, roadmap M6.8 rewritten (first try: plain `.py` run by signed `pythonw.exe`).
- Files changed: backend/pyproject.toml, backend/tests/conftest.py, backend/scripts/check.py, .github/workflows/ci.yml, README.md, docs/*
- Tests run: `python scripts\check.py` → all 6 steps ok, **48 passed**, guarded coverage 88% (total 95%); `check.py --no-windows --fast` (CI variant) ok. Real `%LOCALAPPDATA%\Magnet` untouched.
- Gate status: n/a
- Known limits: **the CI workflow has not run on GitHub** — the repo has no remote yet; it was only verified by running the same script locally. The non-Windows skip branch in conftest is untested (no windows-marked tests exist yet).
- Next: M0 gate check.

### 2026-11-28 — M0.7 CLI entry point
- Built: `magnet/cli.py` (argparse, no new dependency): `--version`, global `--config FILE`, `db upgrade` (reports "empty -> 0001" or "already at revision"), `db current` (never creates the DB; says up to date / behind head). Exit codes 0 / 1 (MagnetError, one-line `error:` on stderr, no traceback) / 2 (usage). `magnet/__main__.py` for `python -m magnet`; `magnet` console script declared in pyproject.
- Files changed: backend/magnet/cli.py, backend/magnet/__main__.py, backend/pyproject.toml, backend/tests/unit/test_cli.py, docs/*
- Tests run: `pytest tests` → **48 passed** (8 new, incl. a real `python -m magnet db upgrade` subprocess run); cli.py 97% covered; ruff + mypy clean (36 files). Manual smoke run against a scratch data dir: `--version` → `magnet 0.0.1`, `db current` → "No database yet", `db upgrade` → "empty -> 0001", `db current` → "Revision 0001 (up to date)". Real `%LOCALAPPDATA%\Magnet` untouched.
- Gate status: n/a
- Known limits: **`magnet.exe` is blocked by Smart App Control** on this PC (confirmed) — use `python -m magnet`. The packaged build (M6.8) must address this.
- Next: M0.8 — pytest config + CI workflow, then the M0 gate.

### 2026-11-28 — M0.6 Database base + first migration
- Built:
  - `database/engine.py` — `create_db_engine(path)`: creates the folder, applies WAL / foreign_keys=ON / synchronous=NORMAL / busy_timeout=5000 on every connection, explicit-BEGIN transaction recipe (D12).
  - `database/models.py` — `Base` with deterministic constraint naming; `SettingRow` (`settings`: key, value_json) and `EngineStateRow` (`engine_state`: key, value).
  - `database/migrations/` (inside the package — D11): `env.py` (uses a passed-in connection, or Magnet settings when run from the alembic CLI; batch mode for SQLite), `script.py.mako`, `versions/0001_initial.py`.
  - `database/migrate.py` — `upgrade`, `downgrade`, `current_revision`, `head_revision`; all failures surface as `DatabaseError`.
  - `backend/alembic.ini` for developer autogenerate commands only.
- Files changed: backend/magnet/database/*, backend/alembic.ini, backend/tests/unit/test_database.py, removed backend/migrations/.gitkeep, docs/*
- Tests run: `pytest tests` → **40 passed** (11 new): PRAGMAs; rollback; FK enforcement; upgrade creates tables at head 0001; idempotent upgrade; downgrade to base + re-upgrade; **models match migrations** (autogenerate diff empty); data survives upgrade; default location from settings; Unicode path; bad path → DatabaseError. Total coverage 95%. ruff + mypy clean (34 files). Dev CLI checked: `python -m alembic upgrade head` / `current` → `0001 (head)`; `alembic check` → no new operations.
- Gate status: n/a
- Known limits: the `settings` table and the TOML settings file both exist; which one wins for UI-edited values is decided when the Settings page is built (M5.7). `env.py` CLI branch is covered by the manual check, not by pytest.
- Next: M0.7 — CLI (`magnet --version`, `magnet db upgrade`).

### 2026-11-28 — M0.5 Core: config, logging, clock, errors
- Built:
  - `core/clock.py` — `Clock` protocol, `SystemClock`, `FakeClock` (advance/set, no going backwards), UTC ms ↔ aware datetime helpers (naive datetimes rejected).
  - `core/errors.py` — `MagnetError` → `ConfigError`, `DatabaseError`, `CollectorError`.
  - `core/config.py` — frozen pydantic-settings `Settings`; precedence overrides > `MAGNET_*` env > TOML file > defaults; settings file = explicit path, else `MAGNET_CONFIG_FILE`, else `<data_dir>/settings.toml` if present; data dir from `%LOCALAPPDATA%\Magnet` (no hardcoded paths); unknown keys and out-of-range values → `ConfigError` listing every problem. Fields so far: data_dir, log_level, log_to_console, debug_sensitive_logging, web_port (1024–65535), title_retention_days (1–3650). Later tasks add theirs.
  - `core/logging.py` — one-line JSON records, `correlation()` context manager, `Sensitive(...)` wrapper + `SENSITIVE_KEYS` (path, title, url, …) redacted unless DEBUG **and** `debug_sensitive_logging`; rotating file `<data_dir>/logs/magnet.log` (5 × 5 MB); idempotent setup.
  - `tests/conftest.py` — autouse fixture points LOCALAPPDATA at a temp folder and clears `MAGNET_*`, so tests never touch real data.
- Files changed: backend/magnet/core/*, backend/tests/conftest.py, backend/tests/unit/test_{clock,config,logging}.py, backend/pyproject.toml (ruff isort first-party fix), docs/*
- Tests run: `pytest tests` → **29 passed**; coverage of `magnet.core` 99% (2 trivial lines). ruff check + format clean; mypy clean on magnet + tests (26 files); import-linter 1 kept. Verified `%LOCALAPPDATA%\Magnet` was not created by the test run.
- Gate status: n/a
- Known limits: redaction relies on sensitive values being passed as `extra` fields, not inside message text — a convention reviewers must enforce (a lint check could come later).
- Next: M0.6 — database engine, Alembic, first migration.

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
