# Magnet V1 — Roadmap (bite-sized)

Source of truth: `Magnet — Master Development Specification v2.1.docx` (referred to as "spec §N").
This file breaks the spec's 7 milestones into small tasks, each about one work session.

## How to use this file

- Work **one task at a time**, in order, unless a task says it can run in parallel.
- A task is **done only when its "Done when" check passes** (a test or a command that shows it). Never mark a task done on claims alone.
- After each task: tick it here (`[x]`) and add an entry to [progress.md](progress.md).
- A **gate** ends each milestone. The user signs off on the gate before the next milestone starts.
- Tasks marked ⏸ depend on answers from the environment questions (task M0.1).
- Paths below are relative to `backend/magnet/` unless they start with `backend/`, `docs/` or `/`.

Status legend: `[ ]` todo · `[~]` in progress · `[x]` done · `[—]` dropped · ⏸ waiting on user input

---

## M0 — Foundation (spec §13, §19)

- [x] **M0.1 Confirm environment** — spec §19 step 1 → see [environment.md](environment.md)
  Ask: Windows edition + admin rights; project root folders and folder-less projects; watched folders and OneDrive sync; browsers + history opt-in; main apps (IDEs, terminal, design, office); Python 3.12 + Git on PATH; extra exclusions. Also the 5 open questions in spec §21.
  Done when: answers recorded in `docs/environment.md`.
- [x] **M0.2 Architecture review** — spec §19 step 2 → see [architecture.md](architecture.md) (decisions D1–D10)
  Walk through modules, data flow, schema, Windows integration points, top risks with the user.
  Done when: decisions and any spec deviations recorded in `docs/architecture.md`.
- [x] **M0.3 Repo skeleton** — spec §18
  `git init`, `.gitignore` (incl. `backend/evaluation/recordings/`), folder tree with empty `__init__.py` files, `README.md`.
  Done when: tree matches spec §18; `git status` clean after first commit.
- [x] **M0.4 Python project** — spec §12
  Install Python 3.12 alongside the existing 3.15 (see environment.md). `backend/pyproject.toml` (Python 3.12, deps from §12), virtualenv, ruff + mypy config (`--strict` on `attribution/`, `database/`).
  Done when: `pip install -e backend[dev]` works; `ruff check` and `mypy` run clean on the empty package.
- [x] **M0.5 Core: config, logging, clock, errors** — spec §12, §17
  `core/config.py` (pydantic-settings, no hardcoded user paths), `core/logging.py` (JSON formatter, correlation ID, no titles/paths at INFO+), `core/clock.py` (injectable UTC-ms clock), `core/errors.py`.
  Done when: unit tests cover config loading from file + env, JSON log shape, fake clock.
- [x] **M0.6 Database base + first migration** — spec §9
  `database/engine.py` (WAL, foreign_keys, synchronous=NORMAL, busy timeout 5 s), Alembic setup, first migration with `settings` and `engine_state` tables only. DB in `%LOCALAPPDATA%\Magnet\magnet.db` (overridable for tests).
  Done when: `magnet db upgrade` creates and migrates a fresh DB; test checks PRAGMAs; upgrade + downgrade tested.
- [x] **M0.7 CLI entry point** — `cli.py`
  Minimal CLI (`magnet --version`, `magnet db upgrade`, `magnet db current`) calling `magnet.database.migrate`. Declare the `magnet` console script — but invoke it as `python -m magnet` on this PC (Smart App Control).
  Done when: commands run from the venv; smoke test passes.
- [x] **M0.8 pytest + CI**
  pytest, pytest-cov, markers (`windows` for real-monitoring tests), CI workflow running ruff, mypy, tests.
  Done when: CI config committed; `pytest` passes locally.
- [x] **M0.9 docs/architecture.md** — first version written during M0.2.
- [x] **🚪 GATE M0** — a fresh clone installs and passes CI; DB created and migrated by one command.
  Passed 2026-11-28 on a fresh local clone (see progress.md). GitHub Actions not yet run (no remote) — the first push must show a green run.

---

## M1 — Observation and recording (spec §5.2–5.5, §10)

### Schema
- [x] **M1.1 Observation tables migration** — spec §9
  `context_log` (no project_id — D4), `files` (+ `in_project_path` — D1a), `file_events`, `file_origins`, `excluded_patterns` (+ default rows from §10). Indexes from §9.
  Done when: migration up/down tested; default exclusions present after upgrade.
- [x] **M1.2 Write queue** — `database/write_queue.py`, spec §9 "one writer"
  Single writer thread consuming a queue; collectors only enqueue. Plus `magnet.lock` so CLI writes directly only when the engine is stopped (D6).
  Done when: tests show concurrent producers, ordered commits, clean shutdown with no lost items; engine refuses to start while lock held.

### Privacy (must exist before anything real is recorded)
- [x] **M1.3 Exclusions + redaction** — `privacy/exclusions.py`, `privacy/redaction.py`, spec §5.2, §10
  Process, title regex, path, extension matching. Excluded app → store only "excluded app active" + timestamp. Default set includes Firefox "Private Browsing" windows.
  Done when: tests prove excluded titles never reach the write queue.
- [x] **M1.4 Pause / resume** — CLI `magnet pause [--for 1h]`, `magnet resume`
  Done when: tests show nothing recorded while paused; timed pause expires.

### Context logger
- [x] **M1.5 Window collector: WinEvent hooks** — `collectors/window_collector.py`, spec §5.2
  Dedicated thread + message loop; EVENT_SYSTEM_FOREGROUND, EVENT_OBJECT_NAMECHANGE; process info via PROCESS_QUERY_LIMITED_INFORMATION; "unknown process" on access denied.
  Done when: unit tests with a simulated event source; one `windows`-marked test on real hooks.
- [x] **M1.6 5-second safety poll** — same module
  Done when: test shows a missed hook event is caught by the poll without duplicates.
- [x] **M1.7 Idle detection** — `collectors/idle.py`
  GetLastInputInfo, 5 min default; lock/sleep ends session.
  Done when: tests with a fake input source and fake clock.

### File watcher
- [x] **M1.8 Known folders** — `collectors/known_folders.py`
  SHGetKnownFolderPath for Desktop, Downloads, Pictures, Screenshots; extra folders from settings. (Not OneDrive-redirected today.)
  Done when: test resolves all four; OneDrive redirection covered with a simulated path; Unicode paths (é) handled.
- [x] **M1.9 Watcher events → observations** — `collectors/file_watcher.py`
  watchdog, **recursive** with skip list (D1); create/modify/rename/move/delete; arrival time recorded immediately; burst batching > 50 events / 2 s in one subtree (D1b).
  Done when: temp-folder tests for each event type, skip-list dirs ignored, a 500-file burst collapses into one activity observation + rescan.
- [x] **M1.10 Pending downloads** — `.crdownload/.part/.tmp/.partial/.download`
  Rename to final name continues the same file; temp files never become records.
  Done when: tests for completed rename and abandoned `.part`.
- [x] **M1.11 Stability check + dedup** — `files/stability.py`
  3 checks 1 s apart, never opens exclusively; merge events within 2 s.
  Must consult `DownloadTracker.is_pending()` before accepting a file (Firefox placeholder, M1.10). Must treat **delete + create of the same path within seconds** as one replace-save (Word / editors saving via `~WRL*.tmp`, M1.10), not as a deleted file plus a new one.
  Done when: tests with a slowly written file and a burst of events; Firefox placeholder held until completion; replace-save is one event.
- [x] **M1.12 File identity at first sight** — `files/identity.py`, spec §5.4
  Volume serial + FileIdInfo (128-bit), fallback 64-bit; FILE_FLAG_BACKUP_SEMANTICS, full sharing, close immediately.
  Done when: test confirms ID stable across rename; another process can delete the file while identity is read.
- [x] **M1.13 Metadata** — `files/metadata.py`
  Size, timestamps, type from extension + signature for common types.
  Done when: tests over a fixture set of file types.
- [x] **M1.14 Overflow detection + 15-min rescan** — `collectors/rescan.py`
  Done when: test simulates overflow; rescan finds files the watcher missed. Also finds files that arrived **during a pause** (D14) and records them without live context.
- [x] **M1.15 Startup catch-up**
  Files changed since last run → recorded with "arrived while not running".
  Done when: test with engine stopped, files added, engine started.

### Origin (spec §5.5)
- [x] **M1.16 Zone.Identifier reader** — `origin/zone_identifier.py`
  Read-only; ZoneId, HostUrl, ReferrerUrl.
  **Also: download a file with Firefox (main browser) and record exactly what it writes.** If no URLs → add task M1.20b.
  Done when: tests on files with and without the stream; stream never modified; Firefox finding recorded in progress.md.
- [x] **M1.17 Recent items (.lnk)** — `origin/recent_items.py`
  Done when: test resolves a fixture .lnk to its full path.
- [x] **M1.18 EXIF** — `origin/exif.py`
  Done when: test extracts capture time and device from fixture images.
- [x] **M1.19 Screenshot context**
  Record foreground window at the second a screenshot file appears.
  Done when: test with simulated window state + new file in Screenshots.
- [—] ~~**M1.20 Chrome/Edge download history (opt-in)**~~ — **dropped (user, 2026-11-28): "I use only Firefox".** Not built. If Firefox history is ever needed, that is M1.20b below.
- [ ] **M1.20b Firefox download history (opt-in)** — ⏸ **deferred (user, M1.16): decide after the M1 7-day run.** Build only if the share of new downloads without `HostUrl` is high. Census at M1.16: 41 downloads with a stream, 36 (88%) with `HostUrl`; the controlled Firefox test couldn't be completed (files not found in any watched folder).
  Copy `places.sqlite` to temp, read only download annotations, read-only; version check.
  Done when: test against a fixture places.sqlite; off by default.

### Assembly
- [x] **M1.21 Engine main loop** — `engine/engine.py`, `engine/pipeline.py`, `magnet run`
  Wire collectors → queue → writer; full pipeline per spec §5.3 in one transaction.
  Done when: integration test: new file in temp watched folder → file, event, origin rows written.
- [x] **M1.22 Retention** — `privacy/retention.py`
  Raw titles cleared after 30 days (`title_redacted = 1`), including titles inside attribution explanations and the FTS index (D2a — those parts land with M3/M4; extend this job then), **and the window title stored with screenshot context in `file_origins.raw_json` (M1.19)**.
  Done when: test with fake clock.
- [x] **M1.23 `magnet status`** — collector health report (`engine/health.py` → `status.json`, `engine/status_report.py`; exit code 3 when unhealthy).
- [x] **M1.24 Footprint check** — CPU < 2% avg, memory < 150 MB (spec §2.8).
  Done when: measurement script and result recorded in progress.md.
- [x] **M1.25 Gate measurements** — during the 7-day run also report: share of new downloads with / without `HostUrl` and `ReferrerUrl` (decides M1.20b); whether reading streams / first bytes changing "Date accessed" matters (decide for M6, see progress M1.16). Result (2026-12-22): 133 of 217 new downloads (61 %) have `HostUrl`, 52 `ReferrerUrl`, 84 neither; reads do change "Date accessed" on this PC, what to do about it stays an M6 decision.
- [x] **🚪 GATE M1** — 7 days continuous on the real machine; no file missed vs. full rescan; excluded apps never stored; clean restart recovery; CPU / memory within targets — CPU < 2 % of one core averaged over the real run (D18; record power source). **Signed off by the user, 2026-12-22.**

---

## M2 — Labelling and replay harness (spec §11.3)

- [x] **M2.0a Basic registry tables** — `projects`, `project_paths`, `project_aliases` migration (moved from M3.1 — D3).
- [x] **M2.0b Basic registry CLI** — `magnet project add/list/edit` (name, paths, aliases). Register the 3 Desktop projects.
  Done when: CLI tests; `files.in_project_path` back-filled for recorded files.
- [x] **M2.1 Attribution interfaces** — `attribution/__init__.py`
  Typed dataclasses/Protocols for inputs (file, observations, registry, learned associations as of arrival — D5, settings) and Decision. No Windows imports; import-linter rule in CI.
- [x] **M2.2 Labelling CLI** — `backend/scripts/label.py`
  Walk eligible files; ask true project or "no project"; save to `evaluation/labels/`.
- [x] **M2.3 Replay runner** — `backend/scripts/replay.py`
  Rebuild engine inputs as of each file's arrival time from recorded data.
- [x] **M2.4 Metrics + evaluate.py** — `backend/scripts/evaluate.py`, spec §11.1
  Precision, automatic rate, inbox rate, inbox recall, calibration bands, Wilson 95% CI; in-project-path files reported separately and excluded from headline precision (D1a); list wrong automatic decisions; save run with engine version + settings to `evaluation/runs/`.
  Done when: metric functions unit-tested with known inputs.
- [x] **M2.4b Eval snapshot** — `magnet eval snapshot | list | delete` → `backend/evaluation/recordings/` (git-ignored); no table, the folder is the list (D2, D24).
  Done when: replay runs against a snapshot after the live DB has redacted titles.
- [x] **M2.5 Anonymised fixture set** — `backend/tests/fixtures/`
  Synthetic paths and titles covering the ambiguous cases.
- [x] **M2.6 Baseline engine** — `attribution/baseline.py`: foreground window at arrival only.
- [x] **M2.7 CI precision guard** — fails if fixture precision drops below last accepted value.
- [x] **🚪 GATE M2** — ≥ 50 labelled files (counted as separate answers, D23); baseline metrics reported and saved. **Signed off by the user, 2026-12-22.**

---

## M3 — Registry and attribution (spec §4, §5.1, §5.6)

### Registry
- [x] **M3.1 Remaining registry tables** — `repositories`, `project_roots` (the rest moved to M2.0a).
- [x] **M3.2 Discovery** — `projects/discovery.py`
  Markers, skip list, depth 4, nested repos as sub-repos. Root is `C:\Users\PC\Desktop` (also a watched folder): the Desktop itself must never become a project.
- [x] **M3.3 Git metadata** — `projects/git.py`
  Read `.git/HEAD` + config directly; remote URL → alias (only for repositories that are a folder of the project, D28). Git itself is not started; see M3.7.
- [x] **M3.4 Registry CLI (rest)** — add/remove roots, accept discovery proposals, stage, exclude, merge (basic add/edit done in M2.0b).

### Sessions
- [x] **M3.5 Sessions migration + manager** — `activity_sessions`, `session_projects`; `sessions/manager.py`.
- [x] **M3.6 Window → project resolution** — per-app rules from spec §5.2 table. Priority: VS Code (default title), JetBrains, Windows Terminal, Firefox.

### Engine
- [x] **M3.7 Evidence families O, D, S, L, F** — `attribution/families.py`, `evidence.py`
  Strongest item per family. Decide here if Git changes (`git status`, at most once a minute per repository, spec §5.1) add anything to the file changes already recorded (D28).
- [x] **M3.8 Scoring (noisy-OR)** — `attribution/scoring.py`
  Done when: hypothesis tests: score in [0,1], monotonic in evidence, no normalization.
- [x] **M3.9 Four-check decision rule** — `attribution/decision.py`
  Strength ≥ 0.60, margin ≥ 0.20, not ambient-only, no decisive contradiction; unsure ≥ 0.25 else unattributed.
- [x] **M3.10 Explanations** — `attribution/explanations.py` (stored form, sentences, `redact_titles`). Wiring `redact_batch` to the stored decisions moved to M3.11: the table did not exist yet.
- [x] **M3.11 Attributions + reviews tables** — append-only, `superseded_by`. Retention clears titles in stored decisions (`explanations.redact_titles`, D2a). Rows keep the project they were given; read them through `projects/merge.py` `merged()` (D29).
- [x] **M3.11b Live decisions** — *added at M3.11, not in the original plan:* the engine decides each new live file with `MagnetEngine` and stores it (`engine/decisions.py` `store`) in the same transaction as the file (spec §3 steps 6–8, architecture §3). Without it nothing fills `attributions` outside tests. User OK 2026-12-13.
- [x] **M3.12 Learned associations** — `attribution/learning.py`, cap 0.8, agree/disagree counts; replay builds them from reviews before arrival only (D5); `attributions.learned_as_of`.
- [x] **M3.13 Re-attribution** — replay unreviewed decisions as new rows.
- [x] **M3.14 Tune in replay** — iterate strengths/thresholds via evaluate.py. (First pass on 206 labels, D38; tune again as labels with a project come in.)
- [ ] **🚪 GATE M3** — replay precision ≥ 85% on labelled set; every decision fully explained; all ambiguous fixtures → inbox; reviews never alter original decisions.

---

## M4 — Search and history, command line (spec §6, §7)

- [x] **M4.1 FTS5 table + migration** — names, titles at arrival, origin domains. (+ extend `privacy/retention.py` to clear expired titles from the FTS index, D2a) → `search/index.py`, migration 0010, D39.
- [x] **M4.2 Query parser: dates** — table-driven. → `search/dates.py`, D40.
- [x] **M4.3 Query parser: types, sources, context** (`project:`, `in Photoshop`, `from github.com`). → `search/parser.py`, D41.
- [x] **M4.4 Query execution + filters** — `search/query.py`. → also migration 0011 (app at arrival), D42.
- [x] **M4.5 `magnet search` CLI** — shows parsed filters. → `search/cli.py`, D43.
- [x] **M4.6 Project history** — collapse repeats. → `search/history.py`, `magnet project history`; made on reading, no `project_events` table, D44.
- [x] **M4.7 Performance test** — 100,000 synthetic records < 200 ms. → `scripts/search_speed.py`: highest median 135 ms.
- [x] **🚪 GATE M4** — missing files found with last known path; parsed filters always shown; < 200 ms on 100k records. **Signed off by the user, 2026-12-22.**

---

## M5 — Web UI and tray (spec §8, §10)

- [x] **M5.1 FastAPI app + local web security** — 127.0.0.1 bind, one-time token → SameSite=Strict cookie, Host + Origin checks, CSRF, CSP, no CORS. → `api/security.py`, `magnet open`, D45.
  Done when: tests reject wrong Host, foreign Origin, missing session, missing CSRF.
- [x] **M5.2 Inbox page** — keyboard (J/K, 1–9, N, X, O, Enter), bulk actions, every action records a review. → `engine/inbox.py`, D46.
- [x] **M5.3 Dashboard** → `engine/overview.py`, page "Overview".
- [x] **M5.4 Search page** — chips + filters. → `search/meaning.py`.
- [x] **M5.5 Projects pages** — list + detail with history. (+ add and edit a project, `projects/folders.py`)
- [x] **M5.6 Accuracy page** — numbers match evaluate.py; "review a sample". → `evaluation/live.py`, `scripts/evaluate.py --live`, D47.
- [x] **M5.7 Settings page** → `core/settings_file.py`, `engine/forget.py`, migration 0012, D48, D49.
- [x] **M5.8 Tray** — pause/resume, pause 1 h, open Magnet, focus, status, exit. → `desktop/`, `engine/focus.py`, migration 0013, D50.
- [x] **🚪 GATE M5** — inbox clearable by keyboard alone; security tests pass; accuracy figures match evaluate.py. **Signed off by the user, 2026-12-23.**

---

## M6 — Reliability and release (spec §5.4, §9, §13)

- [x] **M6.1 Path reconciliation** — same-volume move/rename via file ID. → `engine/reconcile.py`, `files/identity.py` `path_of`, D56.
- [x] **M6.2 Missing-file handling + hash fallback** — SHA-256, partial hash > 512 MB, skip OneDrive placeholders. → `files/hashing.py`, `engine/hashes.py`, `core/background.py`, `Rescanner.find_lost`, D57.
- [x] **M6.3 Cross-volume "probable" matching** → `engine/moved.py`, `files.moved_to_id` (migration 0014), D58.
- [ ] **M6.4 Optional USN journal** — only with elevation.
- [x] **M6.5 Integrity checks + daily backups (keep 7)** → `database/backups.py`, `engine/safety.py`, `magnet db backups`, `magnet db restore`, D59.
- [x] **M6.6 Start at login + crash watchdog** (3 restarts/hour) → `launch.py`, `desktop/autostart.py`, `magnet autostart`, D60. Track the real engine PID (from `magnet.lock`), not the venv launcher's (found in M1.2). "Exit" in the tray is a clean stop, not a crash: do not start Magnet again after it (M5.8). If the database cannot be opened at all, Magnet does not start and there is no tray icon to say so: the user must be told, with the way back (`magnet db restore`, M6.5). **At a real shutdown Magnet does not stop cleanly** (found 2026-12-24, see the log of M6.5): probably Windows ends the venv starter (`pythonw.exe`, no window) first, and Magnet dies with it. Start Magnet without the starter, or make it independent of it, and check with a real sign-out.
  - [x] Check after a real shutdown or sign-out of Windows: Magnet must have stopped cleanly at that time (10 of 10 normal shutdowns, 2026-12-24 to 30).
- [x] **M6.7 Kill-during-write test** → `scripts/kill_test.py`, `tests/integration/test_kill.py`, D61
- [x] **M6.8 Release build, per-user install** → `scripts/build_release.py`, `magnet/install.py`, D62 — ⚠ Smart App Control (D13)
  First prototype: plain `.py` files launched by the signed `pythonw.exe` (no PyInstaller `.exe`). Check it starts at login on this PC with Smart App Control on. Only if that fails: PyInstaller + code signing, or the user's choice on Smart App Control.
  Smart App Control was off on 2026-12-23 (user), and is on again (checked 2026-12-24, before and during the tests).
  - [x] Install it on this PC for real (2026-12-24, 12:24).
  - [x] Sign in once and check that the installed Magnet starts by itself (11 of 11 sign-ins, 2026-12-25 to 31).
  Done when: Magnet starts at login on this PC without being blocked; install needs no admin rights.
- [x] **M6.9 "No user file changed" test** → `tests/guard.py`, `tests/integration/test_no_user_file_changed.py`, D63 — hash a test folder before and after the full suite.
- [x] **🚪 GATE M6** — see spec §13 M6 gate. **Signed off by the user, 2026-12-31.**

---

## M7 — Search by the words inside files (new, after V1)

**Status: OK by the user on 2027-01-01 (D65). M7.1 to M7.9 are done; every folder is off until the user turns one on in Settings.** It changes spec §16 ("no reading file contents") for search only. GATE M3 stays open beside it and does not depend on it.

Why (test of 2027-01-01): 18 of 22 project answers and 106 of 153 "no project" answers have readable text, which cannot be searched today. As a clue for the project, text was too weak, so it does not decide.

### Privacy rules (each one needs a test before GATE M7)

- **P1 Off by default.** The user turns it on for each folder, on the Settings page. No folder is chosen in advance. A subfolder can be left out.
- **P2 Exclusions win.** Excluded files and folders are never opened, also inside a folder that is on. While recording is paused, no text is read.
- **P3 Only known kinds:** PDF, Word, Excel, PowerPoint, plain text and pictures. Never programs, archives, keys, password stores or `.env` files. Files that are only in the cloud are not downloaded.
- **P4 Stays on this PC.** No network (`test_web_server.py`, and `test_text_no_network.py` for the helpers). Recognition uses what is built into Windows.
- **P5 A file of its own:** `text.db` in the data folder, never in `magnet.db`. It is in no backup and no evaluation snapshot. It can always be made again from the files.
- **P6 Deleting is real and immediate.** Turning a folder off, excluding it, or "delete all text" removes the text and overwrites it. Both kinds of "delete history" remove all text too.
- **P7 Gone with the file.** When a file changes, its old text goes at once. When a file is missing, its text goes after 30 days.
- **P8 For search only.** Text is never used to decide, guess or learn a project. An import contract enforces it. Changing this needs a new test and the user's OK.
- **P9 Never in logs,** errors, `magnet status` or file names. Only counts.
- **P10 Visible.** Settings shows which folders are on, how many files have text and how much space it takes. The file's page shows the stored text, with a button to delete it and not read that file again.
- **P11 Read-only and out of the way.** The rules of D57 and D63 apply: no user file is changed or kept open, background priority, not while the PC is busy.
- **P12 Said openly in Settings:** a screenshot can show a password or a bank detail, and Magnet cannot reliably tell. `text.db` is not encrypted; like `magnet.db` it is protected by the Windows account.

### Tasks

- [x] **M7.1 Try the risky parts** → D66 — throwaway scripts, with Smart App Control on: Windows text recognition from the *installed* Python (a package with unsigned compiled files may be blocked; the signed `powershell.exe` as a helper worked in the test), PDF text with a pure Python package, pages of scanned PDFs as pictures.
  Done when: one way is chosen for each and written down as a decision, with time and memory per file.
- [x] **M7.2 Permission** → `text/permission.py`, D67 — which folders are on, and one function that says whether a file may be read (P1–P3).
  Done when: a table of cases passes (off, on, subfolder out, excluded, paused, cloud only, `.env`), and a moved file follows the rules of its new folder.
- [x] **M7.3 `text.db`** → `text/store.py`, D68 — its own schema, full-text index, limit per file, deleting (P5–P7).
  Done when: after each way of deleting, the words are in no file of the data folder, backups included (byte search, as for titles in D39), also when a folder is excluded or turned off; a lost or damaged `text.db` is made again and recording goes on.
- [x] **M7.4 Text from documents** → `text/reader.py`, D69 — PDF, Office and plain text, with limits on size, pages and time. `pypdf`, in a process that can be stopped (D66). Arabic text is left out, not stored scrambled.
  Done when: fixtures in French and English are right, and damaged, encrypted and "zip bomb" files are refused without stopping Magnet.
- [x] **M7.5 Text from pictures** → `text/pictures.ps1`, D70 — screenshots, photos and scanned PDFs; French and English. The PowerShell helper of D66; 0.2 to 0.9 s of CPU per picture, so it needs its own budget in M7.6. `DocumentText.scanned` names the PDF pages without text.
  Done when: fixtures pass, a picture over 10,000 pixels is read, and a helper that hangs is stopped and the file is tried again later.
- [x] **M7.6 Background job** → `engine/texts.py`, D71 — newest files first, in small steps as `engine/hashes.py`. Ask `refusal` again after reading, before the text is stored. When a change of a file is recorded, drop its text at once (P7; the sweep alone takes up to 10 minutes). Remember files without text and why (`Problem.again`, D70), so that they are not read again and again. Long scans: go on later with the pages in `DocumentText.scanned` (40 pages take 30 s). Close `TextReader` when there is nothing to read, and when the engine stops.
  Done when: CPU stays under 2 % of one core on average (D18), no user file changes (test of M6.9), and the status shows done, waiting and failed.
- [x] **M7.7 Search uses it** → `text/finding.py`, D72; highest median with text 163 ms, on mains power — in `magnet search` and the search page; a result says "found in the text" with a short piece around the words. Names come before text. A text whose file has another size or time by now is not shown.
  Done when: old searches give the same results with the feature off, and a search takes under 200 ms with 100,000 files, 20,000 of them with text.
- [x] **M7.8 Settings and file page** → `api/routes/texts.py`, D73 — turn on and off, counts, delete, see the text (P10, P12). Sweep at once after turning a folder on or off (it also hands the new list to the job); "delete all text" turns all folders off (D68); the page on deleting the history says so. Decide what `magnet db restore` does: the old copy can have a folder on that is off now.
  Done when: usable by keyboard alone; text in the page is escaped (a file with HTML in it does nothing).
- [x] **M7.9 P8 and P9 locked in** → `tests/unit/test_text_search_only.py`, `tests/integration/test_text_in_no_log.py`, D74 — import contract, and a test that looks for a secret word in all logs.
  Done when: the accuracy guard gives exactly the same decisions with text on and off.
- [ ] **🚪 GATE M7** — all of P1–P12 have a passing test; on the real PC the user finds 8 of 10 files by words inside them (files picked by the user); CPU within the target over 3 days; the user signs off.

---

## M8 — Quick search box (new, after V1)

**Status: plan, waiting for the user's OK. Nothing is built.** Works without M7 (names, titles, sites, apps) and finds text too once M7 is on.

### Privacy rules

- **Q1 One shortcut, no key logging.** Windows tells Magnet only about the chosen shortcut (`RegisterHotKey`). No keyboard hook.
- **Q2 Nothing typed is kept.** Searches are not stored, logged or used for learning. The box is empty each time.
- **Q3 The box is invisible to the recording.** It is no window in front: it changes no session, no focus and no project guess.
- **Q4 It opens nothing by itself.** Only Enter or a click opens a file. Programs are shown in their folder, not started.
- **Q5 Hidden from screen sharing** where Windows allows it, because results show file names.
- **Q6 It can be turned off,** and nothing shows while the PC is locked.

### Tasks

- [ ] **M8.1 Try window and shortcut** — a small native window (first try: tkinter, which comes with Python) from the *installed* Magnet, with Smart App Control on.
  Done when: it opens over other apps with the cursor in the box, in under 200 ms, on screens with different scaling; the choice is a decision.
- [ ] **M8.2 The shortcut** — first idea `Ctrl+Shift+Space`, can be changed. Not `Ctrl+Alt+…`: on French keyboards that is AltGr.
  Done when: a shortcut that another app has taken is reported in Settings, and it is free again after Magnet stops.
- [ ] **M8.3 Box and results** — the same search as the page (`search/query.py`), while typing; name, project, folder and date; arrow keys, Enter opens, `Ctrl+Enter` shows the folder, Esc closes.
  Done when: results follow typing within 200 ms, an old answer never replaces a newer one, and a missing file says so.
- [ ] **M8.4 Invisible and private** (Q2, Q3, Q5, Q6).
  Done when: a file that arrives while the box is open gets the same guess as without it, and a typed word is in no log and no database.
- [ ] **M8.5 Settings and failure** — on/off, shortcut; if the box fails, recording goes on, as with the tray (D50).
  Done when: the box is made to crash in a test and the engine keeps recording.
- [ ] **🚪 GATE M8** — Q1–Q6 tested; the user uses it for a week and signs off.

---

## After M6
- [ ] Live use until 200 automatic decisions reviewed; confirm ≥ 85% precision with 95% CI lower bound ≥ 80% (spec §11.2).
