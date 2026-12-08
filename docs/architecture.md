# Magnet — Architecture (M0.2)

Version 1 · 2026-11-28 · Based on spec v2.1 §4, §5, §9, §12, §21 and [environment.md](environment.md).
Where this file and the spec disagree, **this file wins**. Every deviation is listed under "Decisions" with its reason.

---

## 1. Processes and threads

```
 ┌───────────────────────── magnet-launcher (tiny) ─────────────────────────┐
 │ started at login · starts the engine · restarts it ≤ 3×/hour · logs it   │
 └───────────────────────────────────┬──────────────────────────────────────┘
                                     ▼
 ┌──────────────────────────────── engine process ──────────────────────────┐
 │                                                                           │
 │  collector threads (know nothing about projects)                          │
 │   ├─ window hook thread  (WinEvent hooks + own message loop)              │
 │   ├─ window poll thread  (5 s safety net)                                 │
 │   ├─ idle thread         (GetLastInputInfo, lock/sleep)                   │
 │   ├─ file watcher        (watchdog / ReadDirectoryChangesW, recursive)    │
 │   └─ rescan thread       (every 15 min + after overflow, low priority)    │
 │            │ observations                                                 │
 │            ▼                                                              │
 │     ┌─────────────┐   file pipeline worker:                               │
 │     │ write queue │──▶ stability → identity → metadata → origin →         │
 │     └─────────────┘    attribution (pure) → one transaction               │
 │            │                                                              │
 │            ▼  single writer thread                                        │
 │      SQLite (WAL)  %LOCALAPPDATA%\Magnet\magnet.db                        │
 │            ▲  reads (any thread, own connection)                          │
 │  ├─ API thread: FastAPI/uvicorn on 127.0.0.1 (writes → command queue)     │
 │  └─ tray thread: pystray                                                  │
 └───────────────────────────────────────────────────────────────────────────┘
        ▲ HTTP (session cookie)                ▲ HTTP (per-install token)
   browser tab (stateless UI)              `magnet` CLI
```

- **One writer.** Only the writer thread writes. Everything else (API, tray, CLI) sends *commands* that go through the same queue.
- **Two readers of the model:** the live pipeline and the replay harness both call the same `attribution.decide(inputs)`.

## 2. Modules and boundaries (spec §12, §18)

| Module | Responsibility | May import |
|---|---|---|
| `core/` | config, JSON logging, `Clock`, errors | stdlib, pydantic-settings |
| `collectors/` | produce raw `Observation`s; no project knowledge | core, privacy, pywin32/ctypes, watchdog |
| `privacy/` | exclusions + redaction *before* enqueue; retention job | core |
| `files/` | identity, metadata, stability, hashing, reconciliation | core, pywin32/ctypes |
| `origin/` | Zone.Identifier, Recent items, EXIF, browser history (read-only) | core, files |
| `projects/` | registry, discovery, aliases, Git metadata | core, database |
| `sessions/` | derive activity sessions from context_log | core, database |
| `attribution/` | **pure** `decide(AttributionInputs) -> Decision`, evidence, scoring, explanations, learning | core (typing/dataclasses only). **No Windows, no DB, no clock.** |
| `evaluation/` | labels, replay, metrics (M2); thin scripts in `backend/scripts/` | core, collectors, database, engine, attribution |
| `search/` | query parser + query builder | core, database |
| `database/` | models, engine, write queue, repositories | core, SQLAlchemy |
| `api/` | FastAPI, security, Jinja/HTMX templates | services only, never raw DB sessions |
| `desktop/` | tray, startup, notifications | core |

Interfaces between modules are typed dataclasses / Protocols in each package's `__init__.py`. An import-linter check in CI enforces the `attribution/` rule.

## 3. Data flow for one new file

1. Watcher event → observation with **arrival time** (UTC ms) enqueued immediately.
2. Temp download names (`.part`, `.crdownload`, …) tracked as pending; final rename continues the same file. Arrival = first temp event.
3. Stability check (3 × 1 s, shared-read only), dedup within 2 s.
4. Identity (volume serial + 128-bit file ID) captured at first sight.
5. Metadata + origin (Zone.Identifier, Recent items, EXIF, screenshot context, opt-in history).
6. Replay-safe inputs built **as of arrival time**: observations before arrival, registry, learned associations as of arrival, settings.
7. `decide()` → Decision (outcome, candidates, evidence, checks, engine version).
8. File + events + origins + attribution written in **one transaction**.

## 4. Windows integration points

| Point | API | Notes |
|---|---|---|
| Foreground / title change | `SetWinEventHook` (ctypes), `WINEVENT_OUTOFCONTEXT` | Filter NAMECHANGE to `OBJID_WINDOW` of the current foreground hwnd — the raw event stream is very noisy |
| Process info | `OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION)`, psutil | Access denied → "unknown process" |
| Idle | `GetLastInputInfo` | No keyboard/mouse hooks |
| Lock / sleep | `WTSRegisterSessionNotification`, power broadcasts | Ends session |
| Known folders | `SHGetKnownFolderPath` | OneDrive-safe |
| File events | `ReadDirectoryChangesW` via watchdog | Overflow detection → rescan |
| File identity | `GetFileInformationByHandleEx(FileIdInfo)`, fallback `GetFileInformationByHandle` | Full sharing, `FILE_FLAG_BACKUP_SEMANTICS`, close at once |
| Zone.Identifier | open `path:Zone.Identifier` read-only | Never modify |
| Recent items | parse `.lnk` in `%APPDATA%\Microsoft\Windows\Recent` | |
| OneDrive placeholders | file attributes `RECALL_ON_DATA_ACCESS` (0x400000) or `OFFLINE` (0x1000) | Never read or hash placeholders. **Not** 0x40000: it doubles as `FILE_ATTRIBUTE_EA`, which 26 ordinary downloads on this PC carry (M1.13) |
| File signature (type check) | `CreateFileW` GENERIC_READ + share read/write/delete, read 16 bytes, close | Python's `open()` does not share delete, so it is not used on Windows |

## 5. Schema changes vs spec §9

| Table | Change | Reason |
|---|---|---|
| `context_log` | **Drop** `project_id`, `resolution_confidence` | D4: resolution is derived at attribution time |
| `context_log` | **Add** `event` (foreground, title_change, poll, idle_start/end, lock/unlock, suspend/resume, paused/unpaused, engine_start/stop) | Spec §4.4 lists these observation kinds but §9 has no column to tell them apart (M1.1) |
| `files` | **Add** `in_project_path` (bool, at arrival) | D1a: report metrics with and without these files |
| `files` | **Add** `public_id`, `arrived_while_not_running` | Spec §9 "random public ID" convention; spec §5.3 startup-catch-up flag had no column (M1.1) |
| `files` | `volume_serial` / `file_id_128` nullable | Identity can fail (access denied); the file is still recorded. Unique pair still enforced when present (M1.1) |
| `context_log` | **Add** partial index `ix_context_log_titled_ts` on `ts` `WHERE window_title IS NOT NULL` — migration 0004 | Title retention visits only rows still holding a title, however long the log grows (M1.22) |
| `files` | **Add** `baseline` (D17) and `path_key` (indexed, Python `casefold` of `current_path`) — migration 0003 | SQLite's `lower()` folds only ASCII, so `ÉCOLE` ≠ `école`; Windows paths are case-insensitive (M1.21) |
| `file_origins` | **Add** `zone_id` | Zone.Identifier's ZoneId is useful on its own (M1.1) |
| `file_events`, `file_origins` | FK to `files` with `ON DELETE RESTRICT` | Spec §5.4: never delete a file's record or its history (M1.1) |
| `excluded_patterns` | Title patterns are case-insensitive regexes; `sign in` / `log in` use word boundaries | Plain words over-matched "design in…", "dialog in…" (M1.1) |
| `projects` | **Add** `public_id`; `type` and `stage` nullable free text — migration 0005 | Spec §9 convention; both are optional when registering (M2.0a) |
| `project_paths` | **Add** `path_key` (case-folded, unique instead of `path`); at most one `is_primary` per project | Windows paths are case-insensitive, accents included (M2.0a) |
| `project_aliases` | **Add** `value_key` (case-folded); unique per project + kind, **not** across projects | Two projects can share a client name: ambiguous evidence must stay visible (M2.0a) |
| `project_paths`, `project_aliases` | FK to `projects` with `ON DELETE CASCADE` | They have no meaning without their project (M2.0a) |
| `repositories`, `project_roots` | **Add** `path_key` (case-folded, unique); `repositories` goes with its project (`ON DELETE CASCADE`); `scan_depth` at least 1, default 4 — migration 0006 | Same reasons as `project_paths`; depth from spec §5.1 (M3.1) |
| `project_merges` (new) | `project_id` (key), `into_id`, `merged_at` — migration 0007 | D29: a merged project keeps its row, so that old labels and decisions still mean something (M3.4) |
| `attributions` | **Add** `learned_as_of` (ts) | D5: replay uses associations as of arrival |
| ~~`eval_snapshots`~~ | not built | D24: the snapshot folder itself is the list |

Everything else as spec §9.

## 6. Decisions

| # | Decision | Source | Reason |
|---|---|---|---|
| D1 | **Watch recursively, track files inside project folders**, with a skip list (`node_modules`, `.git`, `.venv`, `venv`, `__pycache__`, `dist`, `build`, `.next`, `target`, `bin`, `obj`, `.idea`, `.vscode`). Files inside a registered project path are auto-assigned via family O (1.0). Edits there also feed family S as activity. | User | Projects live on the Desktop, which is watched. Spec §6 history lists "files modified in its paths". |
| D1a | **Accuracy metrics report "in-project-path" files separately**, and the headline precision (§11.2 target) **excludes** them. | Claude | They are trivially correct and would inflate precision. |
| D1b | Bursts inside project folders (e.g. `git checkout`, `npm run build` outside skip list) are batched: > 50 events in 2 s in one project → recorded as one activity observation + rescan of that subtree. | Claude | Keeps CPU within §2.8 targets. |
| D2 | **Retention stays 30 days.** Replay over older data uses a **frozen eval snapshot** (`magnet eval snapshot` → `backend/evaluation/recordings/`, git-ignored, local only, deletable). | User | Lets tuning use > 30 days of data without weakening the live privacy default. |
| D2a | Retention also redacts titles inside `attributions.candidates_json` / explanations and the FTS index. | Claude | Otherwise titles leak past 30 days through explanations. |
| D3 | **Basic registry moves into M2** (tables + `magnet project add/list/edit`). Discovery, Git metadata, merge stay in M3. | User | Labelling and the baseline engine need a project list. |
| D4 | `context_log` stores raw observations only; window → project resolution happens inside `attribution` (pure, versioned). | Claude | Keeps collectors project-agnostic (spec §12) and makes registry changes replayable (§2.7). |
| D5 | Replay builds learned associations **from reviews made before the file's arrival**. | Claude | A pure function must not see the future; otherwise replay precision is inflated. |
| D6 | **The API lives inside the engine.** All writes (UI, tray, CLI) go through the engine's command queue. If the engine is not running, write commands from the CLI take a **file lock** (`magnet.lock`) and write directly; the engine refuses to start while the lock is held. | Claude | Spec §9 "web API writes when engine stopped" is impossible because the API runs in the engine. |
| D7 | **Three processes, not two:** launcher (start at login + crash restart), engine, and the stateless browser tab. | Claude | The spec's "small watchdog in the startup entry" is itself a process. |
| D8 | CLI ↔ engine uses the same localhost API with a per-install token from `%LOCALAPPDATA%\Magnet\`, file readable only by the user. | Claude | One protocol; no extra IPC to secure. |
| D9 | Python **3.12**, installed alongside the existing 3.15. | User (M0.1) | Spec target; Windows deps are proven on it. |
| D11 | **Migrations live in `magnet/database/migrations/`**, not `backend/migrations/` (spec §18). The app migrates through `magnet.database.migrate`; `backend/alembic.ini` exists only for developer commands. | Claude (M0.6) | The engine migrates at startup in the installed PyInstaller build, so migrations must ship as package data. |
| D12 | SQLite transactions use SQLAlchemy's recipe: pysqlite autocommit off (`isolation_level=None`) plus an explicit `BEGIN` on each transaction. | Claude (M0.6) | pysqlite's implicit transaction handling breaks rollback of DDL and savepoints. |
| D13 | **Unsigned executables are blocked by Smart App Control on the target PC.** Development uses `python -m …` only. For release, **first try: ship Magnet as plain `.py` files run by the official, PSF-signed `pythonw.exe`** (embeddable or installed Python) instead of a PyInstaller `.exe`. Fallbacks, decided in M6.8: a code-signing certificate (reopens the M0.1 "no code signing" answer) or the user choosing to turn Smart App Control off. | User + Claude (after M0.7) | Spec §12 plans PyInstaller, which produces an unsigned `.exe`. |
| D14 | **Pause state is a file, `<data_dir>/pause.json`**, not a database row. Present = paused (`since`, `until` or null). Atomic writes; unreadable file = stay paused (fail closed). While paused, observations are dropped (not stored); only bare `paused` / `unpaused` markers are stored. **Files arriving during a pause** are not recorded live; the next rescan (M1.14) finds them and records them without live context, like startup catch-up (they go to the inbox). | Claude (M1.4) | CLI, tray and engine must all pause/resume at any moment, including while the engine holds the DB write lock. |
| D15 | **Idle, lock and sleep are detected by polling**, not by messages: idle via `GetLastInputInfo`; lock via `OpenInputDesktop` failing; sleep via a gap between checks ≥ max(6 × interval, 60 s). No keyboard hooks, no hidden window. Idle timestamps are back-dated to the last input. | Claude (M1.7) | Architecture §4 listed `WTSRegisterSessionNotification` / power broadcasts, which need a hidden top-level window; polling is simpler, testable with a fake clock, and has no hooks for antivirus to flag. Cost: lock/sleep times are accurate to one check interval (5 s). |
| D16 | **Arrival time = when Magnet receives the event.** watchdog's Windows reader batches events for its `timeout` (1 s default); Magnet sets it to **0.2 s**, so arrival times are ≤ ~0.2 s late. A completed download carries the time its *temporary* file first appeared (download start, spec §5.3 step 7). | Claude (M1.10) | Measured on this PC: 1 s default → events at +1009 ms; 0.2 s → +222 ms. Attribution uses a ±30 s window, so the remaining skew is irrelevant. |
| D17 | **First run = quiet baseline.** With no record of a previous run, every file already in the watched folders is recorded with `source="baseline"`: followed from then on, never attributed, never in the inbox. Later starts compare disk with the record; differences are `source="startup"` (arrived while not running → inbox unless origin evidence decides). "Last ran" = later of heartbeat and clean-stop time in `engine_state`, so a crash still leaves a usable time. The watcher starts *before* the catch-up scan; a file both report is merged by the stability gate. | Claude (M1.15) | Spec §5.3 is silent on the first run; without a baseline the first start would put ≈ 2,900 existing files (this PC) in the inbox. |
| D18 | **CPU target is strict: < 2 % of one logical CPU**, averaged over steady running (startup catch-up excluded), not Task Manager's whole-machine figure. Measured with `scripts/footprint.py`; the power source is recorded with each result because battery inflates CPU-seconds. **Pass/fail is judged on the 7-day real-use run (GATE M1)**, not on the synthetic stress load (~8 file events/s sustained, which still measures 3.8 %); the synthetic run stays a regression check. | User (M1.24, 2026-11-29) | Spec §2.8 doesn't say which; whole-machine on 14 CPUs would allow 28 % of a core. |
| D19 | **Magnet loads SQLAlchemy's pure-Python modules, never its `.pyd` files** (import finder in `magnet/_pure_sqlalchemy.py`), and **a failed background start is logged and retried in a new process** (`magnet/launch.py`: 10 s up to 10 min, until it works; not if an engine already runs). | User + Claude (7-day run) | Smart App Control blocked `sqlalchemy/sql/_util_cy…pyd` at login on 2 of 8 days and the engine silently never started. `pydantic_core` and `markupsafe` are still compiled; the retry covers those. |
| D20 | **CLI write commands reach the running engine as files** (`<data_dir>/commands/`, `engine/commands.py`): claimed by rename, run on the writer queue, answered in a file. Engine stopped = the CLI takes the lock and runs the same code. Replaced by the localhost API (D8) in M5. | Claude (M2.0b) | D6 forbids a second writer, the engine runs all day, and the API does not exist yet. |
| D21 | **`AttributionInputs` refuses anything newer than it may know**: observations up to `context_as_of` (the arrival by default, at most 30 s later), reviews and focus up to the arrival. Evidence keeps window titles in their own field, never in the reason text. | Claude (M2.1) | Spec §5.6 says both "observations before its arrival" and "±30 s"; the limit is explicit and stored with each decision. Separate titles let retention (D2a) clear them without losing the explanation. |
| D22 | **Replay uses what Magnet knew at arrival, not what has an earlier timestamp** (`engine/inputs.py`, shared with the live pipeline in M3). `idle_start` counts only after the idle threshold, `suspend` only after its `resume`, file events only if written before this file. Rescan and startup finds are not activity. The registry is the current one. | Claude (M2.3) | Those records are back-dated (up to 62 min and 19 h in the real data), so filtering by time alone would show the engine the future. |
| D23 | **How accuracy is counted** (`evaluation/metrics.py`). Files answered together are one judgement (each weighs 1/size); only inbox per day counts every file. A "no project" file that was assigned automatically is wrong. Inbox recall covers only inbox files that have a project. Files inside project folders stay out of the headline (D1a). The 50 labels of GATE M2 are 50 separate answers. | Claude (M2.4) | One zip of 34 pictures would otherwise decide the result. |
| D24 | **Evaluation snapshots** (`evaluation/snapshots.py`) are full copies of `magnet.db`, made only on request. A new snapshot takes titles that retention has cleared since from the older snapshots, so the newest one is complete if one is made per retention period. Deleting one snapshot therefore does not remove its titles from newer ones; `magnet eval delete --all` does. No `eval_snapshots` table: the folder is the list. | Claude (M2.4b) | Testing on more than 30 days (D2) needs one database with all titles and the current projects. A table could disagree with the disk and would need a write to the live database. |
| D25 | **Each invented test case says what is allowed** (`tests/fixtures/attribution.toml`): `auto` (clear, should be assigned), `inbox` (ambiguous: assigning it is a mistake even if the guess is right) or `either` (asking is fine, a wrong project is not). "All ambiguous fixtures go to the inbox" (GATE M3) means the `inbox` cases. | Claude (M2.5) | Precision alone would reward a lucky guess, and some cases have no single right behaviour. |
| D26 | **Accuracy guard** (`evaluation/guard.py`, `tests/fixtures/accepted.json`). The current engine (last in `ENGINES`) fails the tests if, on the invented files, its precision is lower, it assigns more ambiguous files or it misses more clear ones than the accepted result; also if the invented files changed, or the results changed under the same engine version. A new result is accepted by hand: `scripts/evaluate.py --fixtures --accept`. | Claude (M2.7) | Spec 11.3 asks for precision only, but an engine that assigns almost nothing would pass that. |
| D27 | **Discovery rules** (`projects/discovery.py`). The topmost folder with a marker is the project; markers below it are parts, repositories below it are its sub-repositories. Never proposed: the scanned folder itself, and any folder that holds a registered project or is or holds a watched folder. Besides the spec's skip list, folders starting with a dot are skipped. Links are not followed. A `.git` folder counts only with a `HEAD` file. | Claude (M3.2) | One stray `package.json` on the Desktop must not turn the Desktop into a project. Dot folders hold tool caches and worktrees. |
| D28 | **Git details are read from files; Git is never started** (`projects/git.py`). A repository's address becomes an alias only if the repository is one of the project's registered folders; others are stored in `repositories` without an alias. Addresses are stored as `https://host/owner/repo`, without user name, password, token or query, also when typed by hand. An address the user removed is not added again; a discovered one goes when the repository's address changes. Paths in Git files are never followed to the network. `git status` is left to M3.7. | User (own folders only), Claude (M3.3) | A cloned library (`lygia` in Portfolio) is no sign of the project. A repository can make Git run programs, and discovery also looks at other people's code. |
| D29 | **Merging moves the registry and keeps the history** (`projects/merge.py`). Folders, aliases and repositories go to the project that stays, and the old name becomes an alias. The merged project stays as an archived, hidden row; labels and decisions are never rewritten, readers ask `merged()` where a project went. No undo, so the command only shows what would happen until `--yes`. "Unregister" (spec §5.1) is archiving: nothing is deleted. Folders ignored by discovery are in `settings` (`discovery.ignored_folders`) and are still recorded. | Claude (M3.4) | Spec: keep both histories, reviewed decisions never change. |
| D10 | Firefox is the main download browser; its Zone.Identifier contents are verified in M1.16 before deciding on a Firefox history reader (M1.20b). | User (M0.1) | Spec assumes Chromium behaviour. |

## 7. Top risks (spec §21 + this machine)

| Risk | Mitigation |
|---|---|
| Firefox omits download URLs → weak download evidence | Verify in M1.16; M1.20b opt-in reader if needed |
| Recursive Desktop watch causes event floods from project builds | Skip list, burst batching (D1b), footprint check M1.24 |
| Trivial in-project files inflate precision | D1a separate reporting |
| Replay leaks future reviews | D5 |
| Titles leak via explanations past retention | D2a |
| Attribution precision below 85% | Replay tuning, conservative four-check rule, inbox default |
| Unicode paths (e.g. "Technique Résistances Maroc") | Unicode fixtures in watcher, identity and discovery tests |
| Elevated windows, network drives, WSL, Remote Desktop | As spec §21 |
| Antivirus flags the monitor | No injection, no keyboard hooks; unsigned V1 accepted |
| **Smart App Control blocks unsigned executables** (confirmed on the dev PC: `magnet.exe`, `lint-imports.exe` blocked) | Dev: run every tool as `python -m …` (D13). Release: see D13 — a PyInstaller `magnet.exe` would likely be blocked, so start-at-login would fail. |

## 8. Not decided yet (will be settled in the named task)

- ~~`.lnk` parsing~~ → settled in M1.17: own pure-Python [MS-SHLLINK] subset parser (no dependency) + `SHGetPathFromIDListW` via ctypes for shortcuts that hold only an ItemIDList.
- Exact JetBrains title formats → M3.6.
- Firefox history reader in or out → after M1.16.
