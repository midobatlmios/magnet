# Magnet — Progress Log

One entry per finished task (spec §19 step 5). Newest at the top.
Never claim a feature works without a test that shows it.

**Current position:** M0, M1, M2, M4, M5 and M6 signed off by the user (M1.20 dropped; M1.20b not decided yet) · M3.1–M3.14 and M3.11b done; GATE M3 open · M5.1–M5.8 done · M6.1–M6.3 and M6.5–M6.9 done
**Next up:** GATE M7 (M7.1 to M7.9 done; the tests are there, the rest needs the user; M8 is planned, not yet OK). Beside it: normal use with the rule of D64 and inbox answers, then measure again for **GATE M3**. M6.4 (USN journal) is optional and still open. GATE M3 still needs files with a known project: answers in the inbox now count for it

---

### 2027-01-02 — P4 tested: the processes that read text use no network
- Built: `tests/windows/test_text_no_network.py`, for both helpers. They read documents, pictures and broken files that invite them to visit an address on this PC. Nobody came; neither helper made a socket or looked up a name, and neither started another program. No code of Magnet changed. **Every folder is still off.**
- Windows is asked which libraries each helper has loaded: `mswsock.dll` comes with the first socket or name looked up. The test also shows that this is so for both programs.
- The test was tried: network use and a started program, added on purpose to the helpers, were noticed (four of four).
- Files changed: backend/tests/windows/test_text_no_network.py (new), docs/*
- Tests: 5 new, 1,927 in all. Run: the new ones (also three times at once), all Windows tests, the web server and the secret-word test: 58 passed. The full run was not repeated. ruff, mypy and both import contracts clean.
- Gate status: GATE M7 open.
- Known limits: a path to another PC (`\\server\file`) is opened by Windows itself and would not be seen this way; the helpers get bytes and never a path. Tested with Python and Windows of this PC.
- Next: GATE M7, with the user: install, 8 of 10 files, 3 days of CPU.

### 2027-01-02 — M7.9 P8 and P9 locked in
- Built (D74): tests that the text in files never decides a project (P8) and is never in a log, an error, the status or a file name (P9). **Every folder is still off.**
- **Same decisions with text on and off:** all 47 invented files of the accuracy guard, recorded in a database, and a made-up week with answers, learning and deciding again. The text named every project on purpose; scores and reasons are the same too.
- A second import contract: the code that decides, guesses or learns cannot reach the text. Five imports are excepted by name (commands, and showing found files).
- **Found by the new test, a real leak:** when a background task failed, the words of its error went into `status.json`, which `magnet status` shows. Now only the kind of the error is there, as in the log. Nothing leaked on the PC: the text is not installed and every folder is off.
- **Found too:** after an error in the middle of showing results, a search could keep `text.db` locked for a while, so that the engine could not delete it. Corrected, with a test.
- The tests were tried: eight deliberate mistakes (an import, text as evidence, words in the log and in the status, and others) were each noticed.
- Files changed: backend/pyproject.toml, backend/magnet/core/logging.py, backend/magnet/collectors/periodic.py, backend/magnet/text/finding.py, backend/tests/unit/test_text_search_only.py and backend/tests/integration/test_text_in_no_log.py (new), backend/tests/unit/{test_text_finding,test_window_poll}.py, docs/*
- Tests: 1,922 (9 new). In the full run 1,921 passed and the new secret-word test failed: on a busy PC it waited for something that only happens every ten minutes. The test was corrected and then passed six times, three at once; the rest was not run again, and no code of Magnet changed after the full run. ruff, mypy and both import contracts clean, coverage 95 %.
- Gate status: GATE M7 open. **P4 (no network) is tested for Magnet itself (`test_web_server.py`), not yet for the two helper processes that read text;** the gate asks for a test of each rule. Added the same day, see above.
- Known limits: the status says less about a failed background task than before ("RuntimeError" without its words); the log has the place in the code. The five excepted imports are checked by the list of modules, not by the contract.
- Next: GATE M7, with the user.

### 2027-01-02 — M7.8 Settings and file page for the text in files
- Built (D73): a part "Text inside files" in Settings: turn a folder on or off, leave a subfolder out, see how many files have text, how much space it takes and how many wait, delete all text. The page says openly that a screenshot can show a password and that the text is not encrypted. **Every folder is still off** until the user turns one on.
- The page of a file shows what Magnet read, with a button to delete it and never read that file again, also under a new name. It can be allowed again.
- **Turning off deletes at once.** If the text cannot be removed at that moment, the page says so and Magnet tries again after a minute.
- **`magnet db restore` turns reading off in every folder** (was open since M7.3); single files left out stay left out.
- HTML in a file does nothing on the page (tested, and looked at in a browser). Opening, scrolling and deleting a text, and sending the folder form, were done with the keyboard alone in the browser; the other buttons are ordinary ones.
- **Found by a test:** the check that no user file changes (M6.9) failed until it also used the two new actions. The line above the results from M7.7 read badly and was changed.
- Files changed: backend/magnet/api/routes/texts.py (new), backend/magnet/api/{app,services,web}.py, backend/magnet/api/routes/{settings,files}.py, backend/magnet/api/templates/{settings,file,search}.html, backend/magnet/api/static/magnet.css, backend/magnet/text/{permission,store,finding}.py, backend/magnet/engine/{engine,texts}.py, backend/magnet/database/backups.py, backend/magnet/{cli,search/cli}.py, backend/tests/unit/test_text_pages.py (new), seven other test files, docs/*
- Tests: 1,913 (26 new). In the full run 1,912 passed and the one above failed; after the corrections it and all tests of search, text and pages passed (535); the rest was not run again. ruff, mypy and the import contract clean, coverage 95 %.
- Gate status: GATE M7 open.
- Known limits: a file that is moved to another drive gets a new record, so "never read" does not follow it there. Magnet reads only files it knows, so a folder outside the watched ones stays empty; the page says so. Not tried on the real PC: the installed Magnet is older.
- Next: M7.9, the privacy rules P8 and P9 locked in by tests.

### 2027-01-02 — M7.7 Search uses the text
- Built (D72): `magnet search` and the search page also look into the text of files. Files that fit by their names come first; then those found by their text, with a short piece around the words, marked on the page. Filters count for both. **Every folder is still off**, so nothing changes on the PC yet.
- **With the feature off the results are the same:** tested with six kinds of search, and the search makes no `text.db`.
- A text that no longer belongs to its file (other size, time or file) is never shown; the page is filled with others. If `text.db` is damaged or busy, the other results come with one line that says so. The search never repairs or changes it.
- **Found by measuring:** the first version took up to 365 ms with only 4,000 texts. `text.db` now has the row number of the file as its key (version 3), and finding a word that is in all 20,000 texts takes 4 ms instead of 400.
- **Speed, on mains power:** with 100,000 files, 20,000 of them with text, all 33 searches are under 200 ms (median). Highest with text: 163 ms (a word in every file name); one word 84 ms. Highest of all: 193 ms, two projects at once, without text. Slowest single run 200 ms. **On battery the same PC is 2 to 4 times slower,** and then most searches take over 200 ms, also with the code from before M7.7.
- Files changed: backend/magnet/text/finding.py (new), backend/magnet/text/store.py, backend/magnet/engine/texts.py, backend/magnet/search/{query,cli}.py, backend/magnet/api/{routes/search.py,templates/search.html,static/magnet.css}, backend/scripts/search_speed.py, backend/tests/unit/test_text_finding.py (new), backend/tests/unit/test_text_store.py, backend/tests/integration/test_text_deletion.py, backend/tests/guard.py, docs/*
- Tests: 1,887 (25 new). In the full run one integration test and several of the Windows tests failed, and the Windows part was stopped after 15 minutes: too much at once for the PC on battery. Run again in smaller parts, all of them passed. The daily speed test (20,000 files, 4,000 with text, 200 ms) passed. ruff, mypy and the import contract clean, coverage 94 % without the repeated parts.
- Gate status: GATE M7 open.
- Known limits: the total can be slightly too high while files that just changed wait to be read again. Words in the text are found whole or by their beginning, not by a part in the middle. The page was checked by tests, not looked at in a browser.
- Next: M7.8, the settings page.

### 2027-01-02 — M7.6 The background job that reads text
- Built (D71): `TextJob` reads the files in folders that are on, newest first, and puts their text in `text.db`. Once a minute, with at most 1.5 % of one core including the helper processes. **Every folder is off** and the page to turn one on comes with M7.8, so nothing is read on the PC yet.
- **Nothing slips in:** whether a file may be read is asked before opening it and again when its text is stored. Tested: folder turned off, excluded, paused, file changed or deleted while it is read; each time nothing is kept.
- **When a file changes, its old text now goes within about a second** of the change being recorded (was up to 10 minutes).
- Files without text and those that cannot be read are remembered, also after a restart. Too slow or in use: tried again after an hour and a day. Long scans go on 5 pages at a time.
- `magnet status` has a new line, "text in files": off, or how many files are read, waiting and cannot be read.
- Files changed: backend/magnet/engine/texts.py (new), backend/magnet/engine/{engine,pipeline,hashes,health,status_report}.py, backend/magnet/text/{store,permission,process,reader,documents}.py, backend/magnet/database/repositories/files.py, backend/tests/unit/test_text_job.py and backend/tests/integration/test_text_reading.py (new), six older test files, docs/*
- **Found by tests and measuring:** a subfolder turned on again was noticed only after 10 minutes; a look at 20,000 files cost 5 s of CPU the first time and 1.7 s later, now 1 s.
- Tests: 1,862 (27 new), all passed; the four files with time limits ran by themselves after the others. The test that no user file changes (M6.9) now reads text too. ruff, mypy and the import contract clean, coverage 95 %.
- Gate status: GATE M7 open.
- Known limits: **CPU under 2 % is shown with a simulated clock and measured costs, not over days on the real PC;** that is for GATE M7. The helpers' CPU is not in `footprint.jsonl`, which counts only Magnet's own process. The first reading of a big folder is slow: at 0.3 s of CPU per file about 180 files an hour.
- Next: M7.7, search uses the text.

### 2027-01-01 — M7.5 Text from pictures and scanned PDFs
- Built (D70): `TextReader` (was `DocumentReader`) now also reads .png, .jpg, .gif, .bmp, .tif and .webp, and the pages of a PDF that have no text, with the recognition of Windows. **Nothing calls it yet** (M7.6). No new package.
- **Known text found again:** every word in clean pictures of all six kinds; at most one word of 13 missed on a dark screenshot, a turned phone photo and a made scan. Pictures of 12,000 and 11,000 pixels are read in parts, also with a line exactly where a part ends.
- **Refused, and the next file is read:** damaged, not a picture, over 100 million pixels. **A helper that hangs is stopped, and the same file is read later.** A Windows without recognition: a PDF keeps its other text.
- **Changed from M7.4:** the memory limit is set by Magnet from outside. A helper that hangs now also ends when Magnet is killed (tested); before, only one that waits for the next file did.
- Files changed: backend/magnet/text/{process.py,pictures.ps1} (new), backend/magnet/text/{reader,worker,documents}.py, backend/tests/pictures.py (new), backend/tests/windows/{test_picture_reader (new),test_document_reader}.py, backend/tests/unit/test_text_documents.py, backend/tests/guard.py, docs/*
- Tests: 1,835 (17 new). In the full run, seven parts side by side on a busy PC, **1,831 passed and 4 older ones with time limits failed** (overflow rescan, search speed, 500-file burst, folders that come back). Their four files then passed one after the other with nothing beside them. ruff, mypy and the import contract clean, coverage 95 %.
- Measured: 0.2 s of CPU per 1080p picture, memory 69 MB after 30 pictures, 254 MB at most. 40 scanned pages took 30 s, which is exactly the limit; on a busy PC only 8 of them were read in that time.
- Gate status: GATE M7 open.
- Known limits: pictures in Word, Excel and PowerPoint files are not read. No .heic (iPhone), no Arabic, no handwriting tested. All test pictures are made ones; real ones come with GATE M7.
- Next: M7.6, the background job. It should read the pages in `scanned` in a later step, or long scans stay incomplete.

### 2027-01-01 — M7.4 Text from documents, in a process that can be stopped
- Built (D69): `DocumentReader` gives the text of a PDF, a Word, Excel or PowerPoint file (since 2007) or a plain text file. Magnet reads the bytes; another process works out the text, with 30 s and 768 MB at most. **Nothing calls it yet** (M7.6).
- New dependency `pypdf` 7.4.2, pure Python, downloaded with the user's OK. Office files need only the standard library.
- **Good files:** French and English in all kinds, five encodings of plain text. The spec of this project: all 7,416 words the same as with another way of reading the file.
- **Bad files refused, and the next file is read:** damaged, cut off, with a password, a zip bomb (250 MB), an XML bomb, a program called .txt. Also tested: a process that hangs, ends, does not start, or wants too much memory.
- **Found on the way:** `pypdf` puts numbers directly against Arabic words, so leaving out whole words would have lost amounts and dates; now only the Arabic letters go.
- A trial release (temporary folder, deleted again) has `pypdf`, passes its own check and reads the spec.
- Files changed: backend/magnet/text/{documents,pdf,worker,reader}.py (new), backend/magnet/text/store.py, backend/magnet/install.py, backend/pyproject.toml, backend/tests/{documents.py (new),guard.py}, backend/tests/unit/{test_text_documents (new),test_text_store}.py, backend/tests/windows/test_document_reader.py (new), docs/*
- Tests: 1,818 (41 new), all passed, in seven parts side by side. ruff, mypy and the import contract clean, coverage 95 %. `worker.py` shows 43 %, because most of it runs in the other process, where nothing is counted.
- Gate status: GATE M7 open.
- Known limits: PDFs with AES encryption are refused even when everybody can open them (it needs a compiled package). Old .doc, .xls and .ppt are not read. Dates in Excel are only numbers. Tested with small files made by hand and one real document; real PDFs come with GATE M7.
- Next: M7.5, text from pictures.

### 2027-01-01 — M7.3 `text.db`: a file of its own for text, and deleting that leaves nothing
- Built: `text/store.py` (D68): keeping, finding and deleting the text of files, and `sweep`, which takes out what may not be kept any more. The engine sweeps at the start, every 10 minutes and right after a new exclusion. **Nothing puts text in yet**, so there is no `text.db` on the PC.
- **Deleting the history, either kind, now also deletes all text and turns all text folders off;** otherwise the text would be back in minutes.
- **After each way of deleting** (history, everything, folder excluded, folder off, file changed, left by a crash) the word is in no file of the data folder, backups included: byte search in the running engine. Only SQLite's `-shm` file is left out, which holds page numbers and is locked at times. Missing for 30 days: tested with the store alone.
- A damaged, emptied or foreign `text.db` is made again, and recording goes on.
- **Found by measuring** (4,000 texts): erasing half of them word by word would have taken minutes, now 4 s; and the sweep checked every path against all rules each time, now it remembers the answers (0.8 s → 0.3 s of CPU) and runs every 10 minutes, not every minute.
- Files changed: backend/magnet/text/{store,permission}.py, backend/magnet/engine/engine.py, backend/tests/guard.py, backend/tests/unit/{test_text_store,test_text_permission}.py, backend/tests/integration/test_text_deletion.py (new), docs/*
- Tests: 1,777 in all (26 new), in seven parts side by side: **1,776 passed, 1 failed**, a new one that wanted to read the locked `-shm` file. Test corrected; its file passed 4 times of 4. The full run was not repeated after that. ruff, mypy and the import contract clean, coverage 95 % (`store.py` 98 %).
- Gate status: GATE M7 open.
- Known limits: when a file changes, its old text can stay for up to 10 minutes until M7.6 drops it at once. `magnet db restore` can bring back a folder that was turned off since (to be decided in M7.8). Zeros do not reach old copies an SSD keeps by itself.
- Next: M7.4, text from documents.

### 2027-01-01 — M7.2 Permission: which files Magnet may read the text of
- Built: `text/permission.py` (D67). The user's folders are kept in `settings`, all off at first; `TextAccess.refusal` says for one file why it must not be read, or that it may. Nothing calls it yet: **Magnet reads no text, and there is no switch in the page** (M7.8).
- The stored list, the exclusions, a pause and the disk are all on the side of "no" when something is unclear.
- Files changed: backend/magnet/text/ (new), backend/tests/unit/test_text_permission.py (new), backend/tests/unit/{test_projects,test_launch}.py, backend/tests/integration/test_kill.py, backend/pyproject.toml (`attribution` may not import `magnet.text`), backend/scripts/check.py (coverage limit also for `text/`), docs/*
- Tests: 1,751 in all (52 new), run in five parts side by side: **1,750 passed, 1 failed**, `test_the_cli_waits_as_long_as_the_engine_makes_progress`. Its pretend engine wrote the answer straight into the file, so the reader could find it empty. The real engine swaps a finished file in. Test corrected; its file and the new tests pass (69). **Full run repeated after all corrections: 1,751 of 1,751 passed.**
- ruff, mypy and the import contract clean, coverage 95 % (`permission.py` 99 %). mypy had 3 older errors in `test_launch.py` and `test_kill.py`; corrected without changing what the tests check, and the tests concerned pass.
- Gate status: GATE M7 open.
- Known limits: a list of passwords with an ordinary name is not recognised. The first bytes of a file are not compared with its ending here; M7.4 and M7.5 must do that when they read it.
- Next: M7.3, `text.db`.

### 2027-01-01 — M7.1 Ways to read text, tried from the installed Magnet
- **The user's OK** to read text inside files for search: D65. Choices: D66.
- **Pictures and scanned PDFs work** with Smart App Control on, without a new package: Windows' recognition through the signed PowerShell. 52 to 55 of 55 French words and 46 or 47 of 47 English words in made pictures with known text. Damaged and too large files are refused and the helper goes on; a helper that hangs was stopped after the 3 s set for it, and a new one worked.
- **PDF text works** with `pypdf` 7.4.2 (downloaded with the user's OK to a temporary folder, checksum compared): 27 of 28 real PDFs have at least 98 % of the words `pdftotext` finds.
- Files changed: docs/architecture.md, docs/roadmap.md, docs/progress.md. Throwaway scripts only; no code and no dependency added, the installed Magnet was not changed or stopped.
- Tests run: the trials above; not the test suite (no code changed).
- Gate status: GATE M7 open.
- Known limits: **no Arabic**, neither in PDFs nor in pictures. The "phone photo" was a made one (turned 2°, blurred), not a real photo. Windows PowerShell must allow scripts for this one call; it does on this PC.
- Next: M7.2, permission per folder.

### 2027-01-01 — Test: does the text inside files help? And a plan for M7 and M8 (nothing built)
- **Test with the user's OK**, on the snapshot `20270101-110229` and the answered files still on the disk: 22 separate project answers, 153 "no project". Throwaway scripts; the extracted text was deleted afterwards and nothing was saved in Magnet.
- **For search, promising:** 18 of 22 and 106 of 153 have readable text (at least 5 words). Windows' own recognition read all 258 pictures in about 50 s with 4 processes. Real searches were not measured.
- **For the project, too weak:** project name in the text: 5 right, 0 wrong, 7 false alarms. Magnet's first guess and the name together: 3 right, 1 false alarm. First guess and any text clue: 6 right, 7 false alarms. The user's own name was first counted as a sign of Portfolio and taken out after seeing the false alarms, so these numbers are slightly flattering.
- **Planned:** M7 (search by the words inside files, off by default, rules P1–P12) and M8 (quick search box, rules Q1–Q6) in `docs/roadmap.md`. M7 changes spec §16 and becomes D65 with the user's OK.
- Files changed: docs/roadmap.md, docs/progress.md
- Tests run: none (no code changed).
- Gate status: GATE M3 open, not helped by text.
- Known limits: 3 scanned PDFs could not be read; the project folders were not opened, so words from their files were not tried.
- Next: the user's OK, then M7.1 or M8.1.

### 2027-01-01 — The screen alone no longer decides; "about:internet" is no address (D64)
- **The user checked 10 automatic decisions: 0 right, 10 wrong** (all "no project"). Causes: in 8 one window decided (project open in VS Code, or its repository in Firefox); in 2 Explorer plus a learned site "about", which was `about:internet`, the note for "address not known". That one was already visible in the numbers of 2026-12-24 and was overlooked.
- **Fixed:** a fifth check (`about_the_file`) asks for a clue besides the screen; `about:` and the like are not read as addresses, in the evidence, in learning and in the search index.
- **Measured** on a fresh copy (`20270101-110229`, 197 separate answers, 22 with a project): wrong automatic decisions 11 → 0, right ones 0 → 0, right first guesses 16 of 22 before and after. Inbox recall 80.7 %, 11.8 files per active day. Saved in `evaluation/runs/`.
- Invented files: 47 (8 new: 3 for these mistakes, 5 clear ones with two clues); 6 with only a window are now `either` instead of `auto`. Result 8 of 8 right, none wrong, none missed; accepted as the new lower limit for the guard.
- Files changed: backend/magnet/attribution/{decision,explanations,families,types}.py, backend/magnet/core/addresses.py (new), backend/magnet/{engine/decisions,search/index}.py, backend/tests/fixtures/*, backend/tests/unit/* (9 files), docs/*
- Tests: **1,699 in all, 1,698 passed** (17 new), 1 left out because the screen was locked (real window hooks; not touched by this change). ruff, mypy and import contract clean, coverage 95 %.
- Gate status: **GATE M3 open**; precision has no data now, because nothing outside project folders is decided automatically on these answers.
- Known limits: 141 files still have "about" as a site in the search index (new ones do not). A lesson with a narrow lead (10 answers for, 9 against) still counts as a weak clue.
- Installed 2027-01-01 11:27: clean stop, running again after 17 s, 17,991 files before and after, database check ok, nothing blocked by Smart App Control.
- Next: normal use and inbox answers; then give Magnet more clues about the files themselves (GATE M3).

### 2026-12-31 — A week on the real PC: stops and starts with Windows (nothing changed in the code)
- Compared Magnet's log with the Windows log from 2026-12-24 17:40 to 2026-12-31 08:46.
- **Stop (M6.6):** at all 10 normal shutdowns or sign-outs Magnet stopped cleanly before Windows went on. On the evening of the 24th Windows itself did not finish shutting down; Magnet had already stopped.
- **Start (M6.8):** running after all 11 sign-ins, 36 to 86 s after the sign-in.
- **One real crash:** on the 28th Windows went down with a blue screen (0x00020001, hypervisor) while Magnet was recording. Magnet ran again 59 s after the next sign-in; the database is sound.
- No errors in the log. 77 warnings, all the known one: Windows reported more changes at once than fit, so the folder was scanned again.
- Seen on the way: 34 new files outside project folders, 7 of them assigned automatically (12 in all). None of the 12 has been checked by the user yet.
- Gate status: all five conditions of spec §13 are met. **GATE M6 signed off by the user, 2026-12-31.**
- Next: check the automatic decisions on the Accuracy page (GATE M3, spec §11.2).

### 2026-12-24 — Learning no longer takes "whatsapp" for a sign of a project
- **The 45 doubtful answers are confirmed** by the user: again "no project" for all, also when asked about the product pictures of 10 December. The old answers count; the tuning of M3.14, which rests on them, stands.
- **Found with them:** what Magnet had learned from the inbox would have decided 22 of the 172 answers, 21 of them wrong. 20 of these came from one word: several WhatsApp pictures were given to one project, so "whatsapp" became a sign of it (0.68, enough to decide alone). The running Magnet would have assigned the next WhatsApp picture this way; none had arrived since the answers.
- **Fixed** (`learning-3`): words that an app writes into every name teach nothing. What was learned is computed from the answers each time, so nothing has to be cleaned up.
- **After it:** 1 of 172 decided, and wrong (the known case of 13 December). On this data learning now neither harms nor helps.
- Files changed: backend/magnet/attribution/learning.py, backend/tests/unit/test_learning.py, backend/evaluation/labels/labels.json (answers confirmed), docs/*
- Tests: **1,682 passed** (1 new), ruff, mypy and import contracts clean, coverage 95 %. Invented files unchanged: 92.3 %.
- Gate status: **GATE M3 open.** Magnet is careful rather than wrong: outside project folders it asks about almost everything, and its first guess is right for 15 of the 20 answers with a project. The 85 % cannot be shown while it decides so little.
- Known limits: the word list is made by hand; an app that is not in it can cause the same mistake. Learned words can be seen and deleted on the Settings page.
- Installed 2026-12-24 17:40: clean stop, running again after 9 s, 16,865 files before and after, database check ok, nothing blocked by Smart App Control.
- Next: GATE M6 (sign out and in).

### 2026-12-24 — `label.py --doubtful`: only the answers Magnet doubts
- Built: `scripts/label.py --doubtful` asks again only about "no project" answers where Magnet saw enough for a project when the file arrived, or would decide for one with what it has learned since. On the real data these are the 45 found by the measurement. Files answered together stay together.
- Magnet's guess is not shown, so that it does not lead the answer. An answer given again is marked in `labels.json` as confirmed and is not asked a third time, so one can stop and go on later.
- Files changed: backend/magnet/evaluation/{doubts,labels,label_cli}.py, backend/scripts/label.py, backend/tests/unit/{test_labels,test_rescan}.py, backend/tests/integration/{test_engine,test_no_user_file_changed}.py, docs/progress.md
- Tests: **1,681 passed** (3 new), ruff, mypy and import contracts clean, coverage 95 %. The full run had 2 failures while the PC was very busy: hashes are made at the lowest priority and got no turn within 20 s, and a scan was faster than its test. Both are intended behaviour of Magnet; the tests no longer depend on the load (checked with every core busy).
- Known limits: only answers that Magnet doubts are asked again. A wrong "no project" where Magnet saw nothing stays; it does not count as a wrong decision, but it does hide a file Magnet should have found.
- Next: the user goes through the 45, then the measurement is repeated.

### 2026-12-24 — Measured for GATE M3 on the answers so far (nothing changed)
- Replayed on a frozen copy (`20261224-132800`): 395 files, 172 separate answers. The 90 files given to a project in the inbox are only **20 separate answers**, because files that landed together count once.
- **Automatic decisions: 1 judged, and it is wrong.** The target (85 %, 200 checked) is not proven. Inbox recall 83.7 % (target 80 %): the right project is Magnet's first guess in 15 of 20 answers.
- **The old answers are in doubt.** All 135 answers given with `label.py` on 13 December say "no project", without exception; five of the eight projects were registered only later. For 39 of them Magnet sees a project (36 times the same one), and for 6 more a word in the name points to a project of today. These 45 decide the result, and only the user can say which are wrong.
- **A lower limit is not the answer:** without the 39, a limit of 0.25 instead of 0.60 gives 4 right and 3 wrong.
- **Why the scores are low:** Firefox was in front at all 20. In 11 of them no window title named the project in the 15 minutes before. Most downloads come from one site that is used for everything, so the address says nothing.
- **Learning helps:** if Magnet had known the other answers given in Magnet, it would decide 22 of 172 instead of 1. By today's answers 1 of these is right; 19 contradict one of the 45 doubtful answers, and 2 are wrong in any case. Best case 20 of 22; this looks into the future and is an upper limit.
- Next: go through the 45 again, then measure once more. No rule is changed before that.

### 2026-12-24 — M6.9 "No user file changed" test
- **The folder test:** a home folder with all kinds of files (marked downloads, photos, hidden, read-only and empty files, two names for one file, Git projects) goes through everything Magnet can do. Afterwards it is exactly the same, down to the change time that NTFS keeps for each file and folder.
- **The watch over all tests:** in each of the 1,678 tests, Magnet's code may touch only its own files. A table says which module may touch which; the modules that look at the user's files may touch none. Rules in D63.
- **Found and fixed:** Git's `HEAD`, `config` and `.git` files were read with Python's normal `open()`. Nothing was changed by that, but for the instant of the read Git could not have replaced such a file. Spec §2.4 asks for full sharing; they are now read that way.
- **Also found:** about once in 100 times Windows leaves out the "modified" message for a quick change (9 of about 1,200 tries; as often without the new watch). In the 3 cases looked at closely, the next change, a new file and a rename arrived normally. The rescan, every 15 minutes, compares size and time and finds it. A test from M1 expected the message every time; it now allows for this.
- Files changed: backend/magnet/projects/{git,discovery}.py, backend/tests/{guard,user_files,conftest}.py, backend/tests/integration/{test_no_user_file_changed,test_file_watcher_disk}.py, docs/*
- Tests: **1,678 passed** (6 new), ruff, mypy and import contracts clean, coverage 95 %. The first full run had 1 failure (the "modified" message) and 2 errors (the tray icon's temporary file was missing in the table); both corrected, and those parts pass.
- Gate status: for GATE M6, "no user file is changed" is met.
- Known limits: the watch does not see other processes (the kill test and the release test start some) or calls that go straight to Windows; the folder test checks how those are made (read only, full sharing). Reading a file may update its "last read" time, as with any program.
- **Installed on the real PC** on 2026-12-24, 13:22 (user OK), as an update over the running Magnet: clean stop, up again 4 s later, 16,837 files before and after, database check ok, nothing blocked by Smart App Control.
- Next: GATE M6.

### 2026-12-24 — M6.8 Release build and per-user install
- **The release** is a plain folder (87 MB): the official, signed Python, Magnet with its packages, and `Install Magnet.cmd` for a double click. `scripts/build_release.py` makes it in about 15 s and downloads nothing.
- **Installing** needs no administrator: the program goes to `%LOCALAPPDATA%\Programs\Magnet`, with a Start menu entry, start at login, an entry in Windows' list of apps, and the `magnet` command in every new window.
- **An update** checks the new version beside the old one first: every file, and whether it loads on this PC. Only then Magnet is stopped and the folders are swapped. If anything fails, the old version stays.
- **Removing** it (Windows' list of apps, or `magnet uninstall`) takes the program away and leaves what was recorded. Rules in D62.
- **Smart App Control is on** on this PC (it was thought to be off): Windows lets the installed copy start.
- Files changed: backend/scripts/build_release.py, backend/magnet/{install,launch,cli}.py, backend/magnet/desktop/{shortcut,autostart}.py, backend/magnet/evaluation/snapshots.py, tests, README.md, docs/*
- Tests: **1,672 passed** (25 new), ruff, mypy and import contracts clean, coverage 95 %. One of them does it all with real processes on data of its own: build, install, start, search, update while Magnet runs, removal from inside the folder. The full run had 1 failure, in the new test of the double click; corrected, and that file passes.
- Gate status: for GATE M6, "installation works without administrator rights" is met in tests.
- **Installed on the real PC** on 2026-12-24, 12:24 (user OK), with `Install Magnet.cmd`: Magnet of M6.7 stopped cleanly, the installed one was up about 10 s later, no record lost (16,813 files), database check ok, PATH only longer at its end, nothing blocked by Smart App Control. From now on the daily Magnet does not run from the repo: new code needs a build and an update.
- Known limits: **the start at a real sign-in is not checked yet.** A build inside a watched folder (the repo is on the Desktop) is not recorded, but the watcher loses events for a few seconds and looks again. A release that is sent to another PC as a `.zip` from the internet is not tested: Windows marks such files and Smart App Control is stricter with them. The version number is still 0.0.1. The evaluation snapshot made so far stays in the repo folder; the settings page of an installed Magnet counts only its own.
- Next: M6.9 — "No user file changed" test.

### 2026-12-24 — M6.7 Kill-during-write test
- **The test:** `scripts/kill_test.py` runs the real engine on invented files in a temp folder, while an invented user saves, downloads, changes, moves and deletes files. The engine is ended the hard way at random moments, also during its start. After each kill the database is checked; at the end Magnet's record must be the same as the disk.
- **Result:** the database was sound after every kill: no damage, no file stored by half, nothing gone that was stored before. In the last round: 120 kills (8 runs of 15), 38 of them during the start.
- **Chosen moments as well** (`test_kill.py`): a copy of the database files at every single step of a database update, the log file cut off at 81 places, each step of going back to a backup, and the first, middle and last step of deleting the history.
- **Four mistakes found and fixed.** The database was sound in all of them, but the work of many steps was not finished afterwards (rules in D61):
  - A kill during the first look at the folders: the old files then came to the inbox as new ones.
  - The same without a kill, for an old file that the user changes or moves in the first seconds.
  - A kill during "Delete the history": the rest of it stayed, also in the backups. Now the next start finishes it.
  - A kill while going back to a backup: the next start would have begun an empty database.
- Files changed: backend/magnet/engine/{engine,pipeline,safety}.py, backend/magnet/database/{backups.py,repositories/engine_state.py}, backend/magnet/collectors/{startup,known_folders}.py, backend/magnet/files/stability.py, backend/magnet/cli.py, backend/scripts/kill_test.py, tests, README.md, docs/*
- Tests: **1,647 passed** (10 new), ruff, mypy and import contracts clean, coverage 95 %. With the fixes switched off, the tests for them fail.
- Gate status: for GATE M6, "killing the engine during writes never corrupts the database" is met in tests.
- Known limits: a kill ends the program, not the PC. **A power cut is not tested:** by SQLite's rules the database stays sound with our settings, but the last changes before it can be lost. A file that is moved from a folder that is not watched into a watched one counts as old during the first minute of a first look. Seen on the way, not looked into: 400 new files at once take about 13 s to be stored, most of it for the decisions.
- **A mistake in the first test runs:** they read the real settings, so the test engine also looked at three real project folders (reading only, stored in temporary databases, deleted since). The script now ignores the user's settings, and those runs do not count above.
- Running on the real data since 2026-12-24, 11:35 (user OK): clean stop in 1.5 s, up again after 10 s, no record lost, database check ok, no errors.
- Next: M6.8 — release build, per-user install (M6.4 is optional and still open).

### 2026-12-24 — M6.6 Start at login and crash watchdog
- **Clean stop at a shutdown:** the engine no longer depends on the small starter program of the venv, which Windows ends first. So Windows can ask Magnet, and it stops cleanly.
- **After a crash** Magnet starts again after 10 s, at most 3 times in any hour. "Exit" and sign-out are never a crash. A start that failed is tried again as before (D19).
- **If Magnet does not come up,** a Windows message says so, with the reason; with a damaged database also how to go back to a backup. `magnet status` shows crashes of the last day and the last failed start.
- **Start at login** can be turned on and off on the settings page, or with `magnet autostart on` / `off`. The shortcut made by hand in M1 is recognised and still works. Rules in D60.
- Files changed: backend/magnet/{launch,cli}.py, backend/magnet/desktop/{autostart,shell}.py, backend/magnet/engine/{status_report,gate,session_log}.py, backend/magnet/api/{services.py,routes/settings.py,templates/settings.html}, tests, docs/*
- Tests: **1,637 passed** (23 new), ruff, mypy and import contracts clean, coverage 95 %. One of them runs the whole background Magnet with real processes, on data of its own: the engine is ended like a crash and comes back; then the starter is ended without asking, and the engine still stops cleanly when it gets Windows' shutdown messages. The full run had 1 failure, in an older test that read a folder setting now replaced for all tests; corrected, and that file passes.
- Gate status: unchanged.
- Known limits: **a real shutdown of Windows is not tested yet**, only the same steps by hand; to check after the next one. An engine that hangs but does not end is not started again (`magnet status` and the tray show it). Ending Magnet in the Task Manager counts as a crash: it comes back; "Exit" is the way to stop it. Memory of the launcher: about 13 MB. Running on the real data since 2026-12-24 08:52: clean stop in 0.9 s, up again after 3 s, nothing failed.
- Next: M6.7 — kill-during-write test (M6.4 is optional and still open).

### 2026-12-23 — M6.5 Integrity checks and daily backups
- **Checks:** a quick one at each start, a full one every week. On the real database they take 0.2 s and 0.4 s (34 MB, read only).
- **Backups:** one a day, the last 7 stay, in `backups` in the data folder. Also one before the database gets a new layout. Each is checked before it counts.
- **The way back:** `magnet db backups` lists them, `magnet db restore [day]` goes back to one while Magnet is off. The database until then is set aside for 7 days.
- **Privacy, not in the spec:** old window titles are cleared in the backups too, and "Delete the history" deletes them. Rules in D59.
- **Older mistake found and fixed** (since M1.22): emptying the log file beside the writer made SQLite drop a write that came in at that moment ("database is locked"). It happens only when old titles are cleared or history is deleted. The log of this PC shows no such pass yet, but it would have started 30 days after the first recording. Now it runs between two transactions.
- Files changed: backend/magnet/database/{backups,write_queue,engine}.py, backend/magnet/database/repositories/engine_state.py, backend/magnet/engine/{safety,engine,health,status_report}.py, backend/magnet/privacy/retention.py, backend/magnet/cli.py, backend/magnet/api/routes/settings.py, templates, tests, docs/*
- Tests: **1,614 passed** (32 new), ruff, mypy and import contracts clean, coverage 95 %. With real damage (an overwritten page, an index that does not match), a crash with changes only in the log file, a file in use, and the whole engine. The first full run had 2 failures: one led to the mistake above; the other was a wait of 20 s that ran out while the PC was busy, and passed in the next two runs.
- Gate status: unchanged.
- Known limits: **the copies are on the same disk**, so they do not help if the disk breaks or the PC is lost. About 250 MB for 7 copies here. If the database cannot be opened at all, Magnet does not start and only `magnet status` and `startup.log` say why (noted at M6.6). A later change of the tables that hold titles must also work on copies with the old layout. Running on the real data since 2026-12-24 08:26 (start at login): check sound, first backup made after 1 s (37 MB), nothing failed.
- **Found, not fixed (M6.6):** the shutdown of 2026-12-23 23:07 (Start menu, the first normal one since M5.8) was not a clean stop: the log ends at 23:03 without "engine stopped". My own restarts are clean, because there only Magnet's window gets the message. Tested with a harmless process: when the venv starter ends, the program behind it dies within 0.01 s. That this happened at the shutdown is likely, not proven. Nothing is damaged (quick check ok, no broken links), but the last seconds before a shutdown can be missing.
- Next: M6.6 — start at login and crash watchdog (M6.4 is optional and still open).

### 2026-12-23 — M6.3 Files that probably moved to another drive
- Built: when a file is gone and a file on another drive has the same content and the same modified time, the old record is marked "probably moved" and points to the new one. The two records stay apart; no answer is copied. Rules in D58.
- Where it shows: the file's page ("Probably now", "Probably before"), the inbox (the old place and its project, so the question is easy to answer), the search (`--status moved`), and `magnet status`.
- **Stricter than the spec,** which asks only for the same content: a licence text or a template is the same in many projects, so the modified time must be the same too.
- Migration 0014 (a column and two indexes). "Delete everything" removes the links first.
- Files changed: backend/magnet/engine/{moved,engine,health,status_report,reconcile,forget}.py, backend/magnet/database/{models.py,repositories/files.py,migrations/versions/0014_probably_moved.py}, backend/magnet/search/{query,cli}.py, backend/magnet/api/{viewer,viewer_data}.py, templates, tests, docs/*
- Tests: **1,582 passed** (35 new), ruff, mypy and import contracts clean, coverage 95 %. One of them runs the whole engine and copies a real file the way Windows does.
- Cost with 100,000 invented files, 20,000 of them missing: about 60 ms once a minute; the migration takes 0.25 s.
- Gate status: for GATE M6, "cross-volume moves are matched only as probable" is met in tests.
- Running on the real data since 2026-12-23, 21:33 (user OK): clean stop in 1.3 s, up again after 7 s, migration 0014 done, no record lost, integrity check ok, no errors. No match, as expected with one drive.
- Known limits: **not tried with a real second drive**, because this PC has only C:; in the tests another folder plays the second drive. The new place must be in a watched folder, and the file needs its hash before it leaves (D57). A tool that sets a new modified time (`cp` without `-p`, `git clone`) gives no match. The pages are checked by tests, not by eye.
- Next: M6.4 — optional USN journal (only with elevation), or M6.5 — integrity checks and daily backups.

### 2026-12-23 — M6.2 Missing files and content hashes
- **Missing files.** Files marked missing are looked for again by their ID, at each start and once a day. A folder that is moved away or deleted is noticed within about 20 seconds, not at the next rescan. A drive that is not connected, or a folder Windows does not let us list, no longer makes its files "missing".
- **Content hashes.** In the background every file gets a SHA-256, or a partial one above 512 MB. It is what M6.3 will recognise a file by on another drive. Rules in D57. `magnet status` shows how many are done and how many wait.
- **Found by measuring:** Windows does not let you rename a folder while a file in it is being read. So large files (over 16 MB) are only read when nobody is at the PC.
- **Found by a test:** a file that grows while it is read would never have ended. Reading now stops at the recorded size.
- On the real data (read only, nothing changed): of 3,720 missing files with an ID, 3,662 no longer exist, 17 are in the Recycle Bin and 41 are in folders that are not watched. None is in a followed place, so the first search will find nothing.
- Files changed: backend/magnet/files/{hashing,metadata,preview}.py, backend/magnet/engine/{hashes,reconcile,pipeline,engine,health,status_report}.py, backend/magnet/core/{background,config}.py, backend/magnet/collectors/rescan.py, backend/magnet/database/repositories/files.py, tests, docs/*
- Tests: **1,547 passed** (37 new), ruff, mypy and import contracts clean, coverage 95 %, core modules 97 %. The PC went into standby during the run; the search speed test failed because of that, and passed when repeated.
- Cost: about 600 files and 1.15 s of CPU per minute while there is work (measured on 3,000 invented files), so about 20 to 25 minutes for the 12,900 files here, then almost nothing.
- Running on the real data since 2026-12-23, 21:11: clean stop in 2 s, up again after 13 s, nothing lost, no errors. The first rounds did 260 and 433 files, so the first pass takes a bit over half an hour here; 60 stored hashes compared with the files, all the same. The search for missing files found none, as expected.
- Gate status: unchanged.
- Known limits: a large file that arrives and leaves again before the PC was left alone for a minute has no hash. A file changed in a project folder that is not watched keeps no new hash. A watched USB disk that is unplugged and plugged in again is no longer watched live until Magnet restarts, only by the scan every 15 minutes (read in the code, not tried).
- Next: M6.3 — cross-volume "probable" matching.

### 2026-12-23 — GATE M5 signed off; M6.1 Path reconciliation
- **GATE M5 signed off by the user.**
- Built: a file that is gone from its path is looked for by its ID before it is marked missing. If it is in a watched folder or in the folder of a registered project, that is a move: the record keeps its history, its project and the answers given. Rules in D56.
- New with it: a file moved into a project folder that is not watched is followed (before, it counted as gone). After each full rescan (15 minutes) Magnet checks whether such files are still there.
- **Fixed on the way:** when a file was renamed over another one, the report about the replaced file marked the renamed one as missing, and the replaced one stayed "present". Now it is the other way round.
- `magnet status` counts these files as "found again".
- Files changed: backend/magnet/engine/{reconcile,pipeline,engine,status_report}.py, backend/magnet/files/identity.py, backend/magnet/collectors/rescan.py, backend/magnet/database/repositories/files.py, tests, docs/*
- Tests: **1,510 passed** (26 new), ruff, mypy and import contracts clean, coverage 95 %, core modules 97 %. With real files: moved to a project folder while Magnet runs and while it is off, renamed and moved at once, folder of origin deleted, names with accents and Japanese.
- Gate status: GATE M3 open. For GATE M6: "same-volume moves and renames are recovered in tests" is met.
- Known limits: nothing is found on FAT or exFAT (USB sticks). A whole folder that is moved out or deleted is only noticed at the next rescan (up to 15 minutes). In a project folder that is not watched, changes to a file are not recorded, only that it has left. Files marked missing before this version are not looked for again (M6.2). Running on the real data since 2026-12-23 (user OK): clean stop after 1.5 s, up again after 6 s, healthy, 16,616 files before and after. No real move has happened there yet.
- Smart App Control is off for now (user): noted at M6.8, which must be checked with it on.
- Next: M6.2 — missing files and hash fallback.

### 2026-12-23 — Pictures and PDFs are shown, not only named (asked for by the user)
- Built: the current row of the inbox shows its picture or PDF, and a group shows all of its files. `V` or a click opens it over the whole window: arrows for the next one in the group, a click for the real size, Esc to close. A single file can be answered from there with the usual keys. The file's page and the accuracy check show it too. Safety rules in D55.
- Files changed: backend/magnet/files/{preview,metadata}.py, backend/magnet/api/{security,web}.py, backend/magnet/api/routes/files.py, templates, magnet.js, magnet.css, tests/unit/test_preview.py, docs/*
- Tests: **1,484 passed** (12 new), ruff, mypy and import contracts clean, coverage 95 %, core modules 97 %. Tried in a browser with invented pictures and a PDF of 3 pages.
- Gate status: unchanged; GATE M5 waits for the user.
- Known limits: HEIC and TIFF pictures, videos and Office files are not shown. After a click into a PDF the keys belong to the PDF: click the page again. Running on the real data since 2026-12-23 (user OK): clean stop after 1.7 s, up again after 15 s, healthy.
- Next: GATE M5 (user), M6.1.

### 2026-12-23 — Everyday folder names are no hint any more (found through a question of the user)
- **Why:** the Portfolio folder is called `project`, so any window with that word in its title (415 records, nearly all Claude and Firefox) pointed to Portfolio. Now such names are not looked for as words (D54).
- Files changed: backend/magnet/attribution/windows.py, tests/unit/test_windows.py, docs/*
- Tests: **1,472 passed** (1 new), ruff, mypy and import contracts clean, coverage 95 %, core modules 97 %. Invented files unchanged: 92.3 %, 0 ambiguous assigned, 0 clear missed.
- On the real data (user OK): restarted, healthy, and 4,328 decisions made again in about 5 minutes, in small steps. Of 171 waiting files, Portfolio is the first suggestion for 24 instead of 31, and 56 have none instead of 52. No file changed its outcome, and the one answered file was left alone.
- Found: the PC slept for 97 s during the run, and the command line counted that as waiting: it said "no answer from the engine" although the engine went on and finished. Not fixed yet.
- Known limits: the list of names is fixed in the code. Portfolio's Git repository is not recorded yet: `magnet project refresh`.

### 2026-12-23 — Places, and one answer for a group of files (asked for by the user: better suggestions)
- **Why:** measured on the real inbox (170 files): 51 had no suggestion, the other 119 only one from recent activity or the window in front, and nobody had answered a file yet, so nothing was learned. Most are screenshots and WhatsApp pictures, for which no project fits.
- **Places** (D52): "Add as a place" on the Projects page, or `magnet project add NAME --type place`.
- **Groups** (D53): files alike that came together are one question. On the real data 172 files are 54 questions; the page takes 0.26 s to prepare.
- **Learning** counts a group as one answer (`learning-2`).
- **`test-results` and `playwright-report` are skipped** (D1): one test run in Conge_4 had recorded about 2,400 files that were gone minutes later. What is recorded there already stays, and a scan does not report files in skipped folders as gone.
- Files changed: backend/magnet/{attribution,engine,projects,collectors,api}, tests, docs/*
- Tests: **1,471 passed** (9 new), ruff, mypy and import contracts clean, coverage 95 %, core modules 97 %. The keys were tried in a browser on invented data; the last change of the script (`Z` also works after a reload) was only tried there.
- Known limits: suggestions are not better before some groups are answered, and nothing measures them yet (all 206 labels say "no project"). The app a file came from is not learned, so screenshots get no learned suggestion. No folder is suggested. Two projects on screen at once can end up in one group: untick.
- Restarted on the real data the same day: healthy, nothing missed. Next: learn the kind of file and the app (step 3), then suggest a folder (step 4). GATE M5 (user), M6.1.

### 2026-12-22 — Three project folders outside the Desktop are watched
- **Why:** Magnet saw the work in Bank Management, Conge_4 and a client project only through window titles, and Bank Management in none of them. Now every new or changed file there counts for its project.
- **Scans stay out of excluded folders** (D51). Before, the files in them were found as new every 15 minutes and thrown away one by one. What was recorded there before the exclusion is not reported as gone. `vendor` (PHP libraries) joins the skip list (D1).
- **`magnet reattribute` works in small steps** (D36): 10 decisions per transaction, about half a second, so other changes are saved in between. The command line waits as long as the engine makes progress; before, it was one step of 23 s with a limit of 30 s. A file answered meanwhile is left alone, and a second command is told that the engine is busy.
- Files changed: backend/magnet/collectors/{file_watcher,rescan,startup}.py, backend/magnet/privacy/{exclusions,redaction}.py, backend/magnet/engine/{commands,reattribute,engine,gate}.py, tests, docs/*
- Tests: **1,462 passed** (9 new), ruff, mypy and import contracts clean, coverage 95 %, core modules 97 %.
- **On the real data since 2026-12-22 19:37** (user OK): clean stop after 0.9 s, up again after 2.4 s. First `conge_4\storage` was excluded, then the three folders were added, all on the Settings page. 1,905 files are recorded as known (871, 672 and 362, as counted before), 24,000 files of Conge_4 are left out, nothing new is in the inbox and no decision changed. Comparing all 7 folders with the record takes 0.5 s and finds no difference. 0.9 % of one core over 30 s, 118 MB.
- Known limits: a folder of your own called exactly `vendor` is not watched. A folder that is already watched itself cannot be registered as a project (register first, then watch). The small steps were only used in tests so far: no real decision had to be made again. Library Management System and Smart Task Manager are not watched.
- Next: GATE M5 (user), then M6.1 — path reconciliation.

### 2026-12-22 — Five more projects registered (pointed out by the user)
- Magnet only knew the three projects on the Desktop. Five more are directly in the user's home folder, and are now registered: Bank Management, Conge_4 (also under the title of its web page), Library Management System, Smart Task Manager and a client project. The home folder (1 level) is now a place where `magnet project discover` looks. No code changed.
- Tried on a copy first (deleted again), then on the real data: 109 of 479 unreviewed decisions were made again with `magnet reattribute --all`, 3 files are now placed automatically, and 54 links between work sessions and the new projects were found.
- **For GATE M3:** the 206 labels say "no project", but they were given when only three projects existed. None of these files points to one of the five, so nothing proves them wrong; still, go through them again (`label.py --redo`) before the gate.
- **Open (done later that day, see above):** these folders are not watched, so work in them is only seen through window titles, and Bank Management is in none of them. The three active ones have about 1,900 files. Conge_4 first needs `vendor` and `storage` to be skipped (24,000 files of libraries and stored data).
- **Found (fixed later that day, see above):** on the running engine `reattribute --all` is one single step of the writer: 23 s for 479 decisions, and the limit is 30 s. Nothing else can be saved meanwhile. It should work in small steps.

### 2026-12-22 — M5.8 Tray, and the evidence for GATE M5
- Built: an icon next to the clock. Its menu says what Magnet is doing and has Open Magnet (also a left click), Pause for 1 hour, Pause until I resume, Project focus and Exit. Blue means recording, a green dot focus, grey paused, an orange "!" that something does not work. Rules in D50.
- **Project focus** (family F) now has its switch: the project picked in the menu counts for new files for 2 hours, or until you leave the PC, lock it, or pause or stop Magnet. Focus alone never decides; the inbox proposes that project first.
- **Magnet now stops cleanly when you sign out or shut down.** Until now Windows just ended it, because it had no window. Tried on a trial Magnet with the messages Windows sends then: stopped after 1.0 s, with its clean-stop mark. (The tray library alone would have told Windows that the PC may not shut down.)
- `magnet run` is now `magnet/app.py`: the engine first, then the page and the tray beside it.
- **Cost** (D18: under 2 % of one core and 150 MB). While nobody uses them, the tray costs 0.16 % and the page less than can be measured (first 0.47 %: its server woke up ten times a second, now it sleeps). The live engine, still without them, used 0.79 % over 7.5 hours. A trial in the background with everything on: 101 MB.
- **GATE M5, inbox by keyboard:** in the browser, with the final code and invented files: 10 files cleared with 12 key presses (1, J, N, K, X, Enter, Space, A) and no mouse.
- **GATE M5, security:** a wrong Host, a foreign Origin, a missing session and a missing CSRF token are all refused (`test_web_security.py`, 29 tests). With the real server running, a link works only once, the PC's other addresses do not answer, Windows' own list of open ports shows only 127.0.0.1, and nothing connects to anywhere else (`test_web_server.py`).
- **GATE M5, accuracy:** the page and `scripts/evaluate.py --live` show the result of the same function, and a test compares what both print.
- Files changed: backend/magnet/{app,cli}.py, backend/magnet/desktop/{icon,tray}.py, backend/magnet/api/server.py, backend/magnet/engine/{focus,inputs,forget,status_report,session_log}.py, backend/magnet/database/models.py, migration 0013, backend/pyproject.toml (pystray, pillow), tests, docs/*
- Tests: **1,453 passed** (210 new since GATE M4; for this task: focus 23, tray 18, real icon on Windows 2, running engine 4), ruff, mypy and import contracts clean, coverage 95 %, core modules 97 %.
- Gate status: GATE M5 open, all three conditions met; the user signs it off.
- **Running on the real data since 2026-12-22 18:09** (user OK; database copied first): 0009 → 0013, page and tray up after 9 s, search index filled after 16 s, no error in the log, 10,792 files before and after. The sessions were rebuilt with the overnight fix: 299 are unchanged, and a false one of 9.5 hours is gone.
- Known limits: Windows 11 hides new icons behind the "^" next to the clock, and calls this one "Python" in its settings until M6.8. No test opens the real menu: right-click the icon once. The menu stays light in dark mode. Locking the PC ends the focus too (the spec only names idle time).
- Next: GATE M5 (user), then M6.1 — path reconciliation.

### 2026-12-22 — M5.7 Settings page
- Built: watched folders, folders to look for projects in, what is never recorded, how long window titles are kept, what Magnet learned, the limits for an automatic decision, and deleting the history. Every change works at once. Rules in D48 and D49.
- Mail and chat apps that were seen on this PC are proposed for exclusion with one click, but not excluded without asking.
- **A folder watched for the first time starts with a quiet baseline.** Otherwise adding a folder would put all its old files in the inbox. It also works for folders added by hand.
- **Deleting the history** has two sizes: only the activity (windows, sessions, titles), or everything Magnet recorded. Projects and settings stay, and your own files are never touched.
- Something learned can be deleted for good: older answers do not teach it again, later ones can.
- Files changed: backend/magnet/api/routes/settings.py, backend/magnet/core/{settings_file,config}.py, backend/magnet/engine/{engine,forget,learned,gate}.py, backend/magnet/privacy/{rules,retention}.py, backend/magnet/collectors/{startup,window_collector}.py, backend/magnet/origin/screenshot.py, backend/magnet/attribution/learning.py, backend/magnet/database/engine.py, backend/magnet/database/repositories/engine_state.py, migration 0012, tests
- Tests: page 22, settings file 13, deleting 5, with the running engine 5.
- Known limits: excluding an app does not remove what was recorded of it before; only deleting the activity does (idea for later: remove one app's past). A comment on the same line as a changed setting is lost. Whole drives can only be added by hand. Frozen test copies (`magnet eval snapshot`) are not deleted; the page says how many there are. Backups (M6.5) must not bring deleted history back. No switch for the browser history: M1.20 was dropped, M1.20b is the user's decision.

### 2026-12-22 — M5.6 Accuracy page
- Built: how often Magnet is right when it places a file by itself, with its 95 % range and the target, the same for files inside project folders (D1a), by kind, and the list of wrong decisions. `scripts/evaluate.py --live` prints the same numbers. Rules in D47.
- **"Check 10 at random"** gives the fairest numbers: Magnet picks the files, not the user.
- **Answers in the inbox now count as labels**, so clearing it also helps GATE M3, which waits for labelled files that belong to a project.
- Files changed: backend/magnet/evaluation/{live,evaluate,labels,label_cli,metrics}.py, backend/magnet/api/routes/accuracy.py, backend/scripts/{evaluate,replay}.py, tests
- Tests: 13.
- Known limits: the real database has no answers yet, so the page will first say "no data yet".

### 2026-12-22 — M5.5 Projects pages
- Built: the list, and a page for each project: what happened in the last 7, 30, 90 or 365 days (D44) with links to the files, its newest files, Git repositories, folders and other names. Projects can be added, edited and archived there.
- The checks for a project folder moved to `projects/folders.py`, so page and command line use the same ones.
- **Found on a copy of the real database** (deleted again): a line of the history with more than 30 files stopped the page with an error. Fixed, with a test.
- Files changed: backend/magnet/api/routes/projects.py, backend/magnet/projects/{folders,cli}.py, backend/magnet/search/history.py, tests
- Known limits: merging projects stays a command (`magnet project merge`), as it cannot be undone. The page of the largest real project takes up to 0.7 s.

### 2026-12-22 — M5.4 Search page
- Built: the search of M4 in the browser. Each part that was read as a filter is shown and can be taken away with a click. Lists for project, type and date add words to the text; two more choose by state (still there, missing) and by decision. Files can be opened from the results.
- The search is only the text in the box, so a search has an address that can be kept or gone back to.
- `magnet search` and the page now take their words for the filters from the same place (`search/meaning.py`).
- Files changed: backend/magnet/api/routes/search.py, backend/magnet/search/{meaning,cli,parser}.py, tests

### 2026-12-22 — M5.3 Dashboard
- Built: the first page, "Overview": is Magnet recording and since when, what does not work, Pause and Resume, how many files wait, the projects by their last activity, and the last file events (many saves of one file are one line).
- Files changed: backend/magnet/engine/overview.py, backend/magnet/api/routes/home.py, tests
- Tests: 17 for the pages of M5.3 to M5.5 together.

### 2026-12-22 — M5.2 Inbox page
- Built: every file Magnet was not sure about, with its best guesses, the reasons, the window in front and the website. Keys: J and K move, 1 to 9 pick a project, N no project, X leave out, O open, Enter why, Space and A select, Z change the last answer. Everything also works with the mouse, and without JavaScript. Rules in D46.
- **"Leave out" is new:** the file counts for nothing. Without it, "no project" would be pressed for files not worth an answer, and Magnet would learn from that. A whole folder can be left out at once.
- **A program is never started from the page.** One wrong key would run a downloaded installer, so its folder is shown instead.
- On a copy of the real database 171 files wait, and 43 more that are no longer on the disk (on a page of their own).
- Files changed: backend/magnet/engine/inbox.py, backend/magnet/api/routes/{inbox,files}.py, backend/magnet/desktop/shell.py, backend/magnet/engine/decisions.py, tests
- Tests: inbox 21, opening files 17.

### 2026-12-22 — M5.1 FastAPI app and local web security
- Built: the web page, inside the engine and only for this PC, and `magnet open`, which opens it. One guard checks every request before any page code runs. Rules in D45.
- **Why so strict for a page on your own PC:** every website you visit can make the browser send requests to "localhost". So a request needs the right address, a session, and for every change also a secret token that only Magnet's own page knows.
- If the page cannot start, recording goes on and `magnet status` says so.
- **HTMX is not used** (the spec names it): it needs inline styles, which the security rules forbid. The forms work without any script.
- **Found:** an error in the log could have named a file, because Windows writes its name into the message. The log now holds the kind of error and its place in the code. The real log (2,370 lines) had no such line.
- **Found:** Windows refuses to replace a small file while someone reads it, and the page reads `status.json` often. The writers now wait for that instant (`core/files.py`).
- On a copy of the real database (deleted again) every link of the site was followed: 939 pages, no error, most in about 20 ms.
- Files changed: backend/magnet/api/{app,security,server,services,web}.py, backend/magnet/api/{static,templates}/*, backend/magnet/core/{files,logging,config}.py, backend/magnet/engine/{engine,health,status_report,commands}.py, backend/magnet/database/engine.py, backend/magnet/privacy/pause.py, backend/magnet/cli.py, backend/pyproject.toml (fastapi, uvicorn, jinja2; httpx2 for tests), tests
- Tests: guard 29, files in use 4, log 3, with the running engine 5.
- Known limits: open Magnet through the tray or `magnet open`. A typed address works only while a session (7 days) is valid.

### 2026-12-22 — GATE M4 signed off by the user
- **Missing files:** all 99 missing files of the real database (a copy) are found by name, with the path of their last event. The real engine is tested with a file deleted while it runs and one while it does not.
- **Filters shown:** every combination of the six kinds of filter and a plain word is printed as it was read.
- **Speed:** 23 searches on 100,000 invented files, medians 5 to 135 ms (target 200 ms), slowest single run 147 ms.
- Known at sign-off: the live database is still at 0009, so `magnet search` and `magnet project history` work on it only after the engine's next start; until now they were tried on copies.
- Files changed: docs/roadmap.md, docs/progress.md
- Next: M5.1. GATE M3 stays open until labelled files that belong to a project exist.

### 2026-12-22 — M4.7 Performance test, and the evidence for GATE M4
- Built: `scripts/search_speed.py`. It makes a database with 100,000 invented files in a temp folder (162 MB; decisions, reviews, events, windows, 21 projects), fills the index with Magnet's own code, times 23 searches the way `magnet search` runs them, and deletes it. About a minute. It exits with 1 if a median is over 200 ms.
- **Result: all under 200 ms.** Medians 5 to 135 ms (highest: two projects at once), slowest single run 147 ms, the first run on a new connection included. Python loading (about 1.2 s for a command) is not part of it; the web page will not have it.
- Every test run does the same with 20,000 files and the same 200 ms, in about 11 s. The slow first version of `project:` (2.2 s on 100,000 files) would fail it.
- **GATE M4, missing files:** a new test with the real engine deletes one file while Magnet runs and one while it does not; `magnet search` finds both, each with its last known path. On a copy of the real database (deleted again) all 99 missing files are found by name, with the path of their last event, and none of them is on the disk any more.
- **GATE M4, filters shown:** a new test runs each kind of filter alone, in pairs and all together, in both orders, and checks what is printed. It fails if a new kind of filter is added without being shown. All 127 combinations were run once.
- Files changed: backend/scripts/search_speed.py, backend/tests/integration/{test_search_speed,test_engine}.py, backend/tests/unit/test_search_cli.py, docs/*. No change to Magnet itself.
- Tests: 1,243 passed (3 new), ruff, mypy and import contracts clean, coverage 97 %.
- Gate status: GATE M4 open, all three conditions met; the user signs it off.
- Known limits: timed on this PC only. The project history has no target: with 100,000 files it takes 0.17 s for 7 days and 0.44 s for a year; look at it again when the project page is built (M5.5).
- Next: GATE M4 (user), then M5.1 — FastAPI app and local web security.

### 2026-12-22 — M4.6 Project history
- Built: `magnet project history NAME`, normally the last 7 days (`--days N`). The newest day first, each day in the order it happened: sessions with their apps, downloads with their website, screenshots, new files, and the changes in the project folders. Rules in D44.
- **No `project_events` table** (a change from spec §9): the history is made from what is stored anyway. Sessions are rebuilt, decisions corrected and projects merged, and a stored copy would keep the old story.
- Small changes are collapsed: "Modified 22 files: dates.py, parser.py, test_search_parser.py and 19 more (44 saves)".
- **Found by the tests:** a session without any recorded window stopped the command with an error. Fixed.
- **Found on a copy of the real database:** most names shown were cache files of the test tools. Changes in such folders are now left out, by name, so that `.github` and `.claude` still count.
- Timed on that copy (deleted again): the whole history of a project takes 0.14 to 0.42 s, Python loading not included.
- Opening the database only to read moved into `search/cli.reader`, which both commands use.
- Files changed: backend/magnet/search/{history,history_cli,query,parser,cli}.py, backend/magnet/projects/cli.py, backend/tests/unit/test_history.py, docs/*
- Tests: 1,240 passed (20 new), ruff, mypy and import contracts clean, coverage 97 % (`search/history.py` 100 %).
- Gate status: GATE M4 open.
- Known limits: **works on the real database only after the engine's next start** (0009 → 0011). The apps of a session are only known for 30 days. The command does not print the ids each entry holds; the web page will link them (M5.5). The watcher still records the cache folders; only the history leaves them out.
- Next: M4.7 — performance test.

### 2026-12-22 — M4.5 `magnet search`
- Built: `magnet search PDFs from last week project:STM`. First how each part was read, then the newest files: type, arrival, path (or where it was last seen), project and score, window, website and why. Options: `--status`, `--outcome`, `--limit` (normally 10). Without words: the newest files. Rules in D43.
- A project name with spaces needs no quotes after `project:`; the parser now gets the names in the registry. Needed because PowerShell removes quotes.
- With a database older than the code it asks to restart the engine, and does not touch it.
- `clean` (safe text for the terminal) moved from `evaluation/label_cli.py` to `core/terminal.py`, and the read-only address of the database to `database/engine.py`, so the search can use them.
- Tried from PowerShell on a copy of the real database (deleted again): ten searches, all read as meant. About 1.5 s each, of which 0.05 s is the search and 1.2 s Python loading, as for the other commands.
- Files changed: backend/magnet/search/{cli,parser,query}.py, backend/magnet/{cli,core/terminal,database/engine,engine/gate,evaluation/label_cli}.py, backend/scripts/replay.py, backend/tests/unit/{test_search_cli,test_search_parser,test_labels}.py, docs/*
- Tests: 1,220 passed (22 new), ruff, mypy and import contracts clean, coverage 97 % (`search/cli.py` 99 %).
- Gate status: GATE M4 open.
- Known limits: **works on the real database only after the engine's next start** (0009 → 0011). Files cannot be opened from the command; that comes with the web page (M5.4).
- Next: M4.6 — project history.

### 2026-12-22 — M4.4 Query execution and filters
- Built: `search/query.py`. `search(session, text, today)` reads a query and runs it: the newest files that fit, how many fit in all, and which projects the names stand for. Each file comes with everything spec §7 asks for: type, project, outcome, path, status, arrival, app and title, domains, score and a one-line explanation. Filters for status and outcome can be passed too. Rules in D42.
- The app in front at arrival is now in the search index (migration 0011, which empties the index; the job fills it again at the next start).
- Lone signs (`invoice - final`) are no longer searched.
- **Found by timing it:** the first version took 2.2 s for `project:` on 100,000 files, because it compared every file with every project folder. Now 68 ms.
- **Found on a copy of the real database:** `from github.com` found nothing, because GitHub sends its files from `githubusercontent.com`. It now uses the table attribution already had.
- Timed: copy of the real database (10,609 files, deleted again): 2 to 16 ms per search. 100,000 invented files with 60,000 decisions: 10 to 75 ms, 123 ms for two projects.
- Files changed: backend/magnet/search/{query,index,parser}.py, backend/magnet/database/models.py, backend/magnet/database/migrations/versions/0011_file_search_app.py, backend/magnet/attribution/families.py (a name only), backend/tests/unit/{test_search_query,test_search_index,test_search_parser}.py, docs/*
- Tests: 1,198 passed (32 new), ruff, mypy and import contracts clean, coverage 97 % (`search/query.py` 99 %). One test checks that the project filter and the project shown agree, for nested folders, decisions and reviews.
- Gate status: GATE M4 open.
- Known limits: no command yet (M4.5). It needs the database at 0011, so M4.5 must say "restart the engine" when it is older. The app is only known for files that arrived while Magnet was watching (779 of 10,609). Folder names are not searched.
- Next: M4.5 — `magnet search`, showing how the query was read.

### 2026-12-22 — M4.3 Query parser: types, sources, context
- Built: `search/parser.py`. `parse(text, today)` reads a whole query, dates included: `PDFs from last week project:STM` becomes type pdf, 14 to 20 December, project STM. What is left is given as words to search; a quoted part is one entry. Rules in D41.
- Read: types (screenshots, PDFs, images, documents, spreadsheets, presentations, archives, videos, audio files, code, design files, fonts), `downloads`, `from github.com`, `in Photoshop`, `while in VS Code`, `project:STM`, `project:"Smart Task Manager"`.
- What a word is (spaces, brackets, quotes) moved from `dates.py` to `search/text.py`, so both parsers share it.
- Files changed: backend/magnet/search/{parser,text,dates}.py, backend/tests/unit/test_search_parser.py, docs/*
- Tests: 1,166 passed (123 new), ruff, mypy and import contracts clean, coverage 97 % (`search/parser.py` 100 %).
- Gate status: GATE M4 open.
- Known limits: nothing uses it yet. `code` is always read as a type, so `QR code` needs quotes. `documents` means Word and text files; PDFs are their own type. Only the apps of the table are known. English only.
- For M4.4: find the project by name or alias, and say so if there is none; two filters of one kind mean "or", different kinds "and"; `github.com` includes its subdomains; store or look up the app in front at arrival; add the apps this PC has recorded to `APPS`; words under 3 characters.
- Next: M4.4 — query execution and filters.

### 2026-12-22 — M4.2 Query parser: dates
- Built: `search/dates.py`. `find_dates(text, today)` finds the dates in a query and gives the days each one covers, with its place in the text, so the rest can be searched as words. `Period.bounds_ms` turns the days into times on this PC. Rules in D40.
- Read: today, yesterday, this/last week, month and year, last Tuesday, last November, November 2026, in November, 12 November (2026), November 12, 2026-11-12, with `from`, `in`, `on` or `during` in front.
- A new language is a new table: a small French one in the tests works without any change to the parser.
- Files changed: backend/magnet/search/dates.py, backend/tests/unit/test_search_dates.py, docs/*
- Tests: 1,043 passed (61 new), ruff, mypy and import contracts clean, coverage 97 % (`search/dates.py` 98 %).
- Gate status: GATE M4 open.
- Known limits: nothing uses it yet (query builder M4.4, `magnet search` M4.5). Not read: `on Monday`, `3 days ago`, `since …`, `between … and …`, `12/11/2026` (day or month first is unclear). `from last week` means that week only, not "since". English only.
- Next: M4.3 — query parser: types, sources, context.

### 2026-12-22 — M4.1 Search index
- Built: `file_search` (one row per file: names at arrival and now, window title at arrival, origin domains) with the FTS5 table `file_search_fts` over it (migration 0010), and `search/index.py`. Any part of a word of 3 characters or more is found, in any case, with or without accents. Rules in D39.
- A file's row is written with its record and updated when it is renamed. A job at engine start, then hourly, adds the files that have none.
- **Retention (D2a) now covers the index.** FTS5 keeps removed text in the file by default; `secure-delete` erases it. Both retention tests were checked against broken copies of the code: without `secure-delete`, or with the old stop rule, they fail.
- Fixed on the way: one retention pass could stop after 2,000 stored decisions and leave the rest for the next hour. It now goes on until every kind of title is done.
- `magnet status` shows a fourth number for titles cleared from the index, and warns about `index_errors`.
- Tried on a copy of the real database (deleted again): 10,533 files indexed in 4.7 s, in batches of at most 135 ms; 701 have a title, 180 a domain; the file grows from 14.0 to 15.2 MB; searches take 1 ms or less; saving a file that is already indexed costs 0.4 ms. Invented data, 100,000 files: 0.2 to 36 ms per search (the real test is M4.7).
- Files changed: backend/magnet/search/index.py, backend/magnet/database/{models.py, migrations/env.py, migrations/versions/0010_file_search.py}, backend/magnet/privacy/retention.py, backend/magnet/engine/{pipeline,engine,health,status_report}.py, backend/tests/unit/{test_search_index,test_database}.py, backend/tests/integration/test_engine.py, docs/*
- Tests: 982 passed (23 new), ruff, mypy and import contracts clean, coverage 97 %.
- Gate status: GATE M4 open.
- Known limits: **takes effect at the engine's next start** (database to 0010). Searches under 3 characters find nothing in the index (M4.4 needs another way for them). The app in front at arrival is not stored here; `in Photoshop` (M4.3) and its filter (M4.4) will need it. If the index update of a *rename* fails, the old name stays until the file changes again.
- Next: M4.2 — query parser: dates.

### 2026-12-22 — GATE M1 and GATE M2 signed off by the user
- **GATE M1**, numbers from `scripts\gate_report.py` today:
  - Continuous: 32 starts since 2026-11-29; no sign of the engine dying on its own since 2026-12-07 09:05 (15 days). One stop stays unexplained (2026-11-29 21:20), known at sign-off.
  - Missed files against a full rescan: 0. Excluded apps stored: 0. Failed starts: 0.
  - Restart recovery: after the improper shutdown of 2026-12-22 the database is intact and the startup catch-up found nothing missed.
  - CPU 0.81 % of one core over 157.7 h (target 2 %), 78 % of it on battery; peak memory 91 MB (target 150 MB).
- **M1.25:** 61 % of new downloads have `HostUrl` (133 of 217), 52 have `ReferrerUrl`, 84 have neither. The first census said 88 % with `HostUrl`, so M1.20b (Firefox history) is now a decision for the user. "Date accessed" does change on this PC; the decision stays in M6.
- **GATE M2:** 206 labelled files = 135 separate answers (target 50). Baseline saved in `evaluation/runs/20261213-213438_baseline-1.json`: 9 automatic decisions, all wrong (every label is "no project").
- Files changed: docs/roadmap.md, docs/progress.md
- Next: M4.1. GATE M3 stays open until labelled files that belong to a project exist.

### 2026-12-22 — Sessions that ran through the night; type errors fixed
- **Bug:** a new run's first `idle_start` is dated at the last input, which can be before its own `engine_start`. Read in time order it closed the session of the run before (2026-12-09 22:03 → 07:32 the next morning), and `engine_start` then forgot that the user was idle, so later sessions of that morning were wrong too.
- **Fix** (`sessions/manager.py` `_records`): such an `idle_start` comes right behind its own `engine_start`, at that time. The recorded rows are unchanged. `DERIVATION_VERSION` is now part of the fingerprint in `settings`, so the engine rebuilds all stored sessions **at its next start**.
- Real log, old rules against new (read-only): only that evening and morning differ. The evening session ends at 22:55:56; three sessions on 2026-12-10 between 07:33 and 09:00 are gone or shorter (no input from 07:32:40 to 09:00:49).
- The 5 mypy errors in test files are fixed (types only, same assertions).
- Files changed: backend/magnet/sessions/manager.py, backend/tests/unit/test_{sessions,scoring,evidence,attributions}.py, docs/architecture.md (D30), docs/progress.md
- Tests: 959 passed (3 new; the two on the bug itself failed before the fix; the random "steps equal a full rebuild" test now also makes early `idle_start`s), ruff, mypy and import contracts clean, coverage 97 %.
- **Found, not fixed:** the viewer (`magnet view`) shows the last window before an unclean shutdown as in front until midnight (2026-12-09: Start menu, 22:55 → 00:00), because `engine_start` does not close a window there. App totals of such days are too high.

### 2026-12-22 — GATE M1: the 6 "crashes" traced, two report bugs fixed
- The gate report counted 6 crashes. Now **4: three deliberate restarts** (2026-11-29 14:10, 2026-12-07 08:54 and 09:05) **and one unexplained** (2026-11-29, silent between 21:20 and 21:26 while the PC stayed on; nothing in Magnet's log or Windows' logs). No sign of the engine dying on its own since 2026-12-07 09:05.
- The other two were Windows ending the engine, miscounted by the report:
  - 2026-12-09 22:56, a normal shutdown: the next run back-dated its first `idle_start` to 32 s before its own `engine_start`, and the report took that row as the old run still alive. `gate.runs()` now finds a run's rows by id, not by time.
  - 2026-12-22, last sign of life 00:26, an improper shutdown of the whole PC (Kernel-Power 41, no blue screen): event 6008 had a lower record number than the boot it belongs to, so it was attached to the boot before. `parse_events()` now sorts by time first.
- After that shutdown: database integrity check ok, startup catch-up found no missed file.
- First lasting evaluation snapshot made (`20261222-111743`); the next one is due before 2027-01-21.
- Files changed: backend/magnet/engine/gate.py, session_log.py, backend/tests/unit/test_session_log.py, docs/progress.md
- Tests: 956 passed (2 new, both failed before the fix), ruff and import contracts clean, coverage 97 %. **mypy reports 5 errors in test files** (test_scoring.py, test_evidence.py, test_attributions.py); the last commit has the same 5, so `scripts\check.py` fails there with or without this change. Fixed in the entry above.
- Found, fixed in the entry above: the same back-dated `idle_start` gives a wrong activity session: 2026-12-09 22:03 → 2026-12-10 07:32, through the night (the engine's last record that evening is 22:55). One of 32 starts is affected.
- Gate status: GATE M1 waited for the user's sign-off, given the same day (entry above).

### 2026-12-13 — M3.14 Tune in replay (first pass)
- The user labelled 206 files (135 separate answers): **all "no project"**, confirmed by the user ("just random stuff"). No labelled file outside a project folder belongs to a project yet.
- First measure, `magnet-1` with `families-1`/`windows-1`: 27 automatic decisions, **all wrong** (25 TRM Website, 2 Portfolio). Baseline: also wrong ones, mainly screenshots of the client's site.
- Causes: 17 decided by recent file changes alone (11–60 changes in 15 minutes in a busy project folder, family S at its 0.60 cap = exactly the auto limit); the others by that plus the client's site (Technique Résistances Maroc) open in Firefox.
- Tuned (D38): S capped at 0.40, browser page words 0.30. **After: 1 automatic decision on the 135 answers (still wrong; VS Code had the TRM project open seconds before an unrelated download, which is real evidence and kept), 134 to the inbox.** Invented files unchanged: 92.3 %, 0 ambiguous assigned, 0 clear missed.
- **GATE M3's precision cannot be shown yet**: precision needs automatic decisions on files that belong to a project, and none of the labelled ones do (files inside project folders are left out on purpose, D1a). `evaluate.py` says "not proven".
- Inbox: 13.7 files per active day over 15 days (target 10 or fewer); unattributed files can be dismissed in bulk (M5).
- Run not saved (`scripts\evaluate.py --save` is the user's step for GATE M2).
- Files changed: backend/magnet/attribution/families.py, windows.py, docs/*
- Tests: 954 passed, ruff, mypy and import contracts clean.
- Gate status: GATE M3 open. Three of four conditions met (every decision explained; ambiguous invented files to the inbox; reviews never alter decisions); precision on the labelled set waits for labelled files that belong to a project.
- Next: label new files as they come (`scripts\label.py`), especially downloads and screenshots made for a project; tune again; then GATE M3.

### 2026-12-13 — Flaky lock test fixed
- `test_lock::test_lock_freed_when_holder_crashes` failed now and then (2 of 4 runs alone). Cause: the test killed the lock holder and took the lock at once, but `TerminateProcess` only starts the ending, the test waited for the launcher process instead of the holder, and Windows frees a dead process's file locks "depending on available system resources" (LockFileEx docs).
- Fix, in the test only: wait until the holder has really ended, then allow up to 5 s for Windows to free the lock. The product is not affected: the engine starts at login, not right after a crash, and a lock freed late only gives one "already running".
- Tests: that test 25 times in a row, 25 passed; the lock tests all pass.
- Files changed: backend/tests/unit/test_lock.py, docs/progress.md

### 2026-12-13 — M3.11b Live decisions (added task, user OK)
- Built: `engine/decisions.py` `LiveAttribution`, given to `FilePipeline` by the engine. Each file is decided by `MagnetEngine` when it is first recorded, and the decision is written in the same transaction as the file (spec §5.3 step 8). Rules in D37.
- A failed decision never costs the file: it runs in a savepoint, is logged, and counted in `decision_errors`; the file stays recorded.
- Not decided: later changes of a file, the first-run baseline, a file that already has a decision. Rescan and startup finds are decided (to the inbox unless their folder decides).
- Live and replay see the same inputs, so replaying a file gives exactly the stored decision (tested).
- **Takes effect at the engine's next start** (with migrations 0006–0009). Files recorded before then stay without a decision: `reattribute` only replays existing decisions.
- Files changed: backend/magnet/engine/decisions.py, pipeline.py, engine.py, backend/tests/unit/test_live_decisions.py, docs/*
- Tests: 954 passed (8 new: a download decided with the window in front, replay gives the same decision, only the first record, baseline never, rescan finds, a failing decision keeps the file and undoes only its own writes, no projects), ruff, mypy and import contracts clean.
- **Timed on a copy of the real database** (copied read-only while the engine ran, upgraded to 0009, deleted again): every one of the 7,245 non-baseline files decided exactly as `LiveAttribution` does, each undone afterwards. **About 15 ms per file** (median 14.6 ms, 95th percentile 23 ms, max 98 ms; CPU median 15.6 ms). At this PC's rate (about 500 new files a day since 2026-11-29) that is under 10 s of CPU a day, far inside the D18 budget (2 % of one core is about 1,700 s a day). A burst of 50 files costs under a second.
- Outcomes on those files: 3,350 auto (Portfolio 2,907, TRM Website 235, Magnet 208, nearly all saved inside the project folder), 16 unsure, 3,879 unattributed. Not judged: no labels yet.
- Gate status: GATE M1 still open; the footprint after the restart confirms the cost in real use.
- Known limits: projects and reviews are read again for every file (fine for a few files a minute; cache them if the footprint says so).
- Next: M3.14 — tune in replay (needs the labels).

### 2026-12-13 — M3.13 Re-attribution
- Built: `engine/reattribute.py` (`reattribute()`: decides again the current, unreviewed decisions, by default those of another engine version; a different answer becomes a new row, the old one is kept and points to it) and `python -m magnet reattribute [--all] [--dry-run]` (runs through the engine's command files when it is running, D20; `--dry-run` only counts, from a read-only connection, and shows how outcomes would move). Rules in D36.
- Same view as the first decision: what Magnet knew at the arrival, the same context delay, reviews made before the arrival only.
- Files changed: backend/magnet/engine/reattribute.py, commands.py, backend/magnet/cli.py, backend/tests/unit/test_reattribute.py, docs/*
- Tests: 946 in total (7 new: old engine's decision decided again as a new row, old row unchanged; this engine's left alone unless `--all`, then unchanged; reviewed never replayed; dry run writes nothing; the original context delay kept; CLI without a database and on an empty one). Ruff, mypy and import contracts clean.
- **`test_lock::test_lock_freed_when_holder_crashes` is flaky:** it failed in this run and once alone, and passed in others. It kills a process holding the lock and takes the lock at once; on Windows the killed process's handle can take a moment to close. Lock code untouched since M1; to fix separately.
- Gate status: n/a
- Known limits: all in one transaction, which holds the writer while it runs; fine for the few decisions there will be at first, to batch if it gets slow. There are no stored decisions until M3.11b.
- Next: M3.14 — tune in replay.

### 2026-12-13 — M3.12 Learned associations
- Built: `attribution/learning.py` (`learn(reviews, as_of)`: domain and file-name-word associations with agreeing and disagreeing counts) and `engine/learned.py` (`load_facts`: what each review says, from the database; works on older databases and snapshots without the table). Replay now passes the reviews to `build_inputs`, which learns from those made **before each file's arrival** only and sets `learned_as_of` (D5). Rules in D35.
- **Decision: window patterns are not learned**, because they are pieces of window titles and would outlive the 30-day retention (D2). The spec lists them; the user can overrule this.
- Associations are computed from reviews, not stored: the spec's `learned_associations` table (visible and deletable) waits for the settings page (M5).
- No reviews exist yet, so replay results are unchanged for now.
- Files changed: backend/magnet/attribution/learning.py, families.py (`hosts`, `name_tokens` made public), backend/magnet/engine/learned.py, inputs.py, backend/magnet/evaluation/replay.py, backend/tests/unit/test_learning.py, docs/*
- Tests: 939 passed (10 new: what one review teaches, words that cancel out, "no project" counts against, newest review per file, nothing from the arrival on, order of reviews does not matter and the cap holds (property tests), a learned word reaches the engine, reviews read from the database with merges and skips, old database), ruff, mypy and import contracts clean.
- Gate status: n/a
- Known limits: learned words are unweighted (a word in one file name counts like the domain). Not used live until M3.11b.
- Next: M3.13 — re-attribution.

### 2026-12-13 — M3.11 Attributions and reviews tables
- Built: migration 0009 (`attributions`, `reviews`; spec §9 plus `learned_as_of`, `has_titles`), `database/repositories/attributions.py` (`add`, `current`, `history`, `review`, `latest_review`, `current_project`) and `engine/decisions.py` (`store`, `load`: decision ↔ row). Rules in D34.
- Append-only: a new decision adds a row and links the old one (`superseded_by`); **a reviewed decision is never replaced**; a later review is a new row and the newest counts. Wrong reviews are refused ("correct" naming another project, a skipped review naming one).
- Retention (from M3.10): stored decisions older than 30 days lose their window titles (`decision_titles` in the retention result, health and `magnet status`); each row is visited once; an unreadable one does not stop the job.
- **Found a gap in the roadmap:** nothing makes the running engine decide new files and store them. Added as **M3.11b Live decisions**, which needs the user's OK because it changes the engine running for GATE M1.
- **The live database is now behind by four migrations (0006–0009).** Nothing changes until the engine restarts; then it updates by itself.
- Files changed: backend/magnet/database/models.py, migrations/versions/0009_attributions_reviews.py, repositories/attributions.py, backend/magnet/engine/decisions.py, health.py, status_report.py, backend/magnet/privacy/retention.py, backend/tests/unit/test_attributions.py, docs/*
- Tests: 929 passed (14 new: migration up and down keeps other data, constraints, round trip, superseding chain, reviewed decisions kept, reviews appended, review rules, merged projects, retention old/new/unreadable), ruff, mypy and import contracts clean.
- Gate status: n/a
- Known limits: no command shows or reviews decisions yet (inbox M5). Not tried on a copy of the real database: the tables are empty until M3.11b.
- Next: M3.12 — learned associations.

### 2026-12-13 — M3.10 Explanations
- Built: `attribution/explanations.py`. `to_json()` / `from_json()`: the whole decision as stored data (outcome, engine version, the four checks, every candidate with its score and all its items, the counted one per family marked; format number 1). `redact_titles()` clears every window title in it and says how many; reasons stay. `explain()` turns a decision into sentences: "Assigned to Atlas (0.92).", one sentence per counted family, strongest first ("Code had it open when it arrived (atlas-web) (direct, 0.85)."), the failed checks ("Left to you: another project is too close."), up to two runners-up.
- **Moved to M3.11:** wiring the retention job (`redact_batch`) to stored decisions. There is no `attributions` table yet; M3.11 creates it and wires `redact_titles` in.
- Files changed: backend/magnet/attribution/explanations.py, backend/tests/unit/test_explanations.py, docs/*
- Tests: 8 new (round trip of assigned, unsure and empty decisions; any title round-trips and is cleared (property test); counted items; sentences per outcome, with and without titles, unknown project), with the attribution tests; ruff, mypy and import contracts clean. Full suite after M3.11.
- Gate status: n/a
- Known limits: English only. Sentences are for the command line now and the UI in M5; the wording may change there.
- Next: M3.11 — attributions and reviews tables.

### 2026-12-13 — M3.9 Four-check decision rule
- Built: `attribution/decision.py`: `checks()` (strength ≥ 0.60, margin ≥ 0.20, not ambient-only, no decisive contradiction), `outcome()` (auto only if all pass; else unsure from 0.25, else unattributed) and `MagnetEngine` (evidence → scores → checks; one window resolver per registry). Rules in D33.
- `MagnetEngine` is now **the current engine** in `evaluation/evaluate.py` (`ENGINES`), so `scripts\evaluate.py` uses it by default and the accuracy guard (D26) checks it. The accepted bar is still `baseline-1`'s: raising it (`--fixtures --accept`) is left to the user.
- Invented files, first run: 85.7% precision, 1 ambiguous assigned, 1 clear missed. Two causes fixed: a file inside a project folder failed the margin when another project's IDE was in front (now decisive, D33); after a pause, the window before it was still taken as in front (now forgotten after pause, sleep and stop, D32 changed). **After: 92.3% (12 of 13), 0 ambiguous assigned, 0 clear missed** (baseline 55.6%, 6, 3).
- Left for M3.14: `chat-picture-while-working`, a chat app's picture saved while VS Code was in front, is assigned to that project.
- Files changed: backend/magnet/attribution/decision.py, families.py, backend/magnet/evaluation/evaluate.py, backend/tests/unit/test_decision.py, test_evidence.py, docs/*
- Tests: 907 passed (13 new, among them a property test: auto exactly when all four checks pass, else unsure exactly from 0.25), ruff, mypy and import contracts clean.
- Gate status: n/a (GATE M3 after M3.14)
- Known limits: not run on the real database yet (no labels to judge it; M3.14). Decisions are not stored yet (M3.11).
- Next: M3.10 — explanations.

### 2026-12-13 — M3.8 Scoring (noisy-OR)
- Built: `attribution/scoring.py` (version `scoring-1`): `score()` takes the strongest item per family, multiplies it by the family weight from `AttributionSettings` and joins the families with a noisy-OR, `1 - prod(1 - w * s)`; `candidates()` scores every project on its own evidence and returns those above 0, best first (equal scores: lower id first), with all their items kept for the explanation.
- No normalization: a project's score depends only on its own evidence. One weak candidate (0.3) stays at 0.3.
- Files changed: backend/magnet/attribution/scoring.py, backend/tests/unit/test_scoring.py, docs/*
- Tests: 894 in total (12 new). Hypothesis tests ("done when"): score always in [0, 1]; more evidence, a stronger item or a bigger weight never lowers it; another project's evidence never changes it. Ruff, mypy and import contracts clean.
- **Two older tests failed once in the full run** (`test_file_watcher_disk::test_create_modify_rename_delete`, `test_lock::test_lock_freed_when_holder_crashes`) and passed when run again alone. Both are about timing on the real disk and processes, not touched here; watch whether they fail again.
- Gate status: n/a (GATE M3 after M3.14)
- Known limits: the score treats families as independent witnesses, which they are not always (D and S often come from the same window). Weights stay at 1.0 until tuning (M3.14).
- Next: M3.9 — four-check decision rule.

### 2026-12-13 — M3.7 Evidence families O, D, S, L, F
- Built: `attribution/families.py` (one function per family) and `attribution/evidence.py` (`gather()`: all evidence for one file, per project, by family and strongest first; `strongest()` per family). Rules and starting strengths in D32. Pure: no clock, disk or database (import contract kept).
- O: inside a project folder 1.0; address on the project repository 0.85 (also `codeload.github.com`, `raw.githubusercontent.com`), on its domain 0.80. D: window in front at arrival as `windows.py` resolves it, nearby windows (±30 s) × 0.75, screenshot window in full. S: time in front and file changes in the last 15 min, half-life 5 min, at most 0.6. L: 0.3 → 0.8 with agreeing reviews (domain, file-name word, title phrase). F: 0.5.
- **Decided (roadmap question): `git status` is not added.** All projects are in a watched folder, so it would only repeat file changes Magnet already records, and it means starting Git on other people's code (D28).
- **Not used: Windows Recent items.** M1.17 built the reader, but nothing records Recent items per file yet, and the engine may not read the disk. Needs a task of its own (record them with the file, like origins) if replay shows Photoshop or Office files going unattributed.
- Files found by a rescan or at startup get no D, S, F or title-based L: their time is only when Magnet noticed them.
- Reasons never hold a window title or a full address: titles go in `window_title` (D2a), addresses are shown as the alias they matched.
- Files changed: backend/magnet/attribution/families.py, evidence.py, types.py (`strongest_per_family` shared), backend/tests/unit/test_evidence.py, docs/*
- Tests: 882 passed (37 new: each rule, nested folders, accents, look-alike folders and repositories, broken addresses, locked and idle time, windows after the arrival, polls counted once, session strength always in [0, 0.6] (property test), learned strength rising and capped, rescan files), ruff, mypy and import contracts clean.
- Gate status: n/a (GATE M3 after M3.14)
- Known limits: nothing uses the evidence yet (scoring M3.8, decision M3.9). Not tried on the real database: without scoring there is nothing to measure; M3.8/M3.9 will run it in replay. A learned window pattern is matched as a phrase in the title; M3.12 decides what it stores. Strengths are untuned.
- Next: M3.8 — scoring (noisy-OR).

### 2026-12-09 — M3.6 Window → project resolution
- Built: `attribution/windows.py` (rules and starting strengths in D31): VS Code family, JetBrains, full paths in any title, File Explorer, browsers (repository, words), other apps (words). Returns every matching project; `single_project()` takes one only if it is strictly strongest.
- Sessions use it: `refresh_with_registry()` reads the current projects on every run and rebuilds all sessions when the registry or the rules changed. This settles the M3.5 limit.
- Survey of the real log first (counts and title shapes): VS Code uses the default title; Windows Terminal shows no paths (`cmd.exe`, `wsl.exe`); File Explorer shows folder names only; the Claude app is always titled "Claude".
- Real data (a copy, deleted again): 913 of 12,852 window records resolve to a project, no ties. Firefox 685 (by page title words, mostly TRM Website), VS Code 195, File Explorer 33. 24 of 124 sessions get a project: TRM Website 3.7 h, Portfolio 0.4 h, Magnet 0.2 h of 47 h of sessions.
- **Finding:** work on Magnet happens mostly in the Claude app, whose title never names a project, so it is almost invisible here. Tray focus (family F, M5.8) or recent file activity in the project (family S, M3.7) has to carry it.
- Tests: 845 passed (24 new: every rule, look-alike names, accents, paths with spaces, nested project folders, ties; sessions rebuilt after a registry change), ruff, mypy and import contracts clean.
- Known limits: JetBrains is built from its documented title format, not seen on this PC. A customised `window.title` in VS Code is not understood. Terminal titles help only if the prompt puts the path there. Browser words are weak and can be wrong (a page that only mentions a project).
- Next: M3.7 — evidence families O, D, S, L, F.

### 2026-12-09 — M3.5 Sessions
- Built: migration 0008 (`activity_sessions`, `session_projects`) and `sessions/manager.py` (rules in D30): `derive_sessions()` (pure) splits the context log into sessions that end at idle, lock, sleep, pause or engine stop; `refresh()` keeps sessions that are final and rebuilds the rest; `SessionJob` runs it in the engine at start and every 5 minutes, through the writer.
- Projects per session: time share of the window in front and time-weighted confidence, from a resolver. No resolver exists yet (M3.6), so `session_projects` stays empty until then.
- Tried on a copy of the real database (deleted again): 124 sessions from 2026-11-29 to today, built in 0.5 s; the next refresh took 0.02 s. Ended by idle 59, sleep 29, stop 18, lock 17, 1 open. Median 8 min, longest 3.3 h; 28 shorter than a minute.
- **The live database is still at 0005**: the running engine gets the tables and the job at its next start, and then builds all sessions once by itself.
- Tests: 821 passed (19 new, among them a property test: refreshing in steps gives the same sessions and projects as one full rebuild), ruff, mypy and import contracts clean.
- Known limits: an engine that dies ends its session at its last record, which can be much earlier than the real end (the heartbeat is not in the log). Very short sessions (unlock and lock again) are kept; whether history (M4.6) hides or merges them is decided there. When the registry changes, sessions are not rebuilt yet: wire `full=True` with M3.6.
- Next: M3.6 — window → project resolution.

### 2026-12-08 — M3.4 Registry commands (rest)
- Built: `magnet project root add | remove | list` (where to look), `project discover` without a folder (uses those), `project discover --ask` (for each find: add, always ignore, not now), `project ignore [FOLDER] [--remove]`, `project merge FROM INTO [--yes]` (D29). Stage was already in `project edit --stage`.
- Merging and labels: labels of a merged project count for the one it became part of, in `evaluate.py` and in the counts of `label.py`.
- Tried on a copy of the real database (deleted again): search folder saved, `hallmark` ignored and not proposed again, TRM Website merged into Portfolio as an experiment. The live registry is unchanged.
- **The live database is still at 0005, the code is at 0007.** Until the engine restarts, listing, adding and editing projects, labelling, evaluating and `discover FOLDER` work; `root`, `ignore`, `merge` and `refresh` answer that the engine must be restarted. Checked on the live database and by test.
- After the restart, run once: `project refresh`, and if wanted `project root add` for the Desktop and `project discover --ask` to ignore `hallmark` and `lygia`.
- Tests: 802 passed, ruff, mypy and import contracts clean.
- Known limits: a merge cannot be undone. Discovery runs only when asked.
- Next: M3.5 — sessions.

### 2026-12-08 — M3.3 Git metadata
- Built: `projects/git.py` (branch and address, read from the files in `.git`) and `projects/repositories.py` (finds the repositories of a project and stores them with the alias), rules in D28. `magnet project add` and `edit` do it when folders change; `python -m magnet project refresh` does it for all projects. `project discover` now shows addresses.
- User decision: only the address of a project's own repository counts automatically.
- Real projects, stored in a copy of the database (deleted again): Magnet, Portfolio and TRM Website each got their own GitHub address; `lygia` inside Portfolio gave no alias.
- **Not in the live database yet:** it needs the tables of M3.1, so `project refresh` refuses until the engine has restarted. After that the user (or Claude) runs it once. `project add` works before the restart and says that the Git details come later.
- Left out: the rate-limited `git status` of spec 5.1. Nothing uses it yet, and file changes are already recorded; to decide in M3.7.
- Tests: 790 passed, ruff, mypy and import contracts clean.
- Known limits: the address is read again only on those commands, not automatically when it changes. Only `origin` counts (or the first remote if there is none). Includes and `insteadOf` in Git's config are ignored. The branch is read but not stored.
- Next: M3.4 — rest of the registry commands.

### 2026-12-08 — M3.2 Discovery
- Built: `projects/discovery.py` (rules in D27) and `python -m magnet project discover FOLDER [--depth N]`, which only shows what it finds. It writes nothing: accepting proposals and saving roots and repositories is M3.4.
- Real Desktop (2.4 s): proposes `hallmark` and `lygia`, the two cloned repositories the user skips for labelling. The three registered projects are recognised and not proposed again. It also found a second copy of `lygia` inside `cv portfolio mohamed bouamlat`, as a sub-repository of Portfolio.
- For M3.3: the spec adds every repository's remote URL as an alias. For a cloned library like that one, downloads from its page would then count for Portfolio.
- Tests: 755 passed, ruff, mypy and import contracts clean.
- Known limits: projects without a marker (design, documents) are not found and are added by hand. A Git worktree outside its project is proposed as a project of its own.
- Next: M3.3 — Git metadata.

### 2026-12-08 — M3.1 Remaining registry tables
- Built: migration 0006 with `repositories` (Git repositories of a project) and `project_roots` (folders to scan for projects). Nothing fills them yet: discovery is M3.2, Git details M3.3.
- Tried on a copy of the real database (deleted again): 0.4 s, every row kept, integrity check ok.
- **The live database is still at 0005.** The running engine was not restarted, to keep the GATE M1 run uninterrupted. It updates the database by itself at its next start, also after a PC restart. `magnet db current` says "behind head 0006" until then.
- `magnet project list` refused any database that was not the newest; it now only needs the project tables, so it works until that restart.
- Tests: 738 passed, ruff, mypy and import contracts clean.
- Next: M3.2 — discovery.

### 2026-12-08 — M2.7 Accuracy guard
- Built: `evaluation/guard.py` and `tests/fixtures/accepted.json` (D26). It runs as a normal test, so `scripts\check.py` and CI include it without a new step.
- Accepted now: `baseline-1`, 10 of 18 correct (55.6%), 6 ambiguous files assigned, 3 clear ones missed. The M3 engine has to be at least this good in all three from the moment it becomes the current engine.
- Checked that it really fails: with the accepted value raised by one, the test stops with "precision fell from 61.1% to 55.6%". Tests also cover a careless engine and one that assigns nothing. Not run on GitHub yet (nothing pushed).
- Tests: 732 passed, ruff, mypy and import contracts clean.
- Known limits: 39 files, so one file moves precision by several points. A wrong project for a file inside a project folder does not count in precision (D1a).
- Next: GATE M2 (user labels, then `scripts\evaluate.py --save`) and GATE M1; then M3.1.

### 2026-12-08 — M2.6 Baseline engine
- Built: `attribution/baseline.py` (`baseline-1`). It looks only at the window in front at arrival and assigns the file if the title contains, as whole words, the name, a folder name or a name alias of exactly one project. Several projects = unsure, none = unattributed. Files noticed later (rescan) have no window. Kept simple on purpose: it is the bar for M3, so it should not be improved.
- `scripts\evaluate.py` uses it by default (`--engine inbox` for the empty one); `--fixtures` runs an engine on the invented files.
- Invented files: 19 of 39 assigned, precision 55.6% (10 of 18 outside project folders), 9 wrong, 6 of 21 ambiguous ones assigned, 3 of 11 clear ones missed. A test fixes these exact results.
- Real data: 2 of 74 files assigned (5.3% of the 38 separate questions), 1 to Portfolio and 1 to TRM Website. Not known yet if they are right: no labels. No run saved.
- Tests: 720 passed, ruff, mypy and import contracts clean.
- Known limits: the invented set is full of traps, so its 55.6% is no forecast for real files. GATE M2 still needs the labels and a saved baseline run (`scripts\evaluate.py --save`).
- Next: M2.7 — CI precision guard.

### 2026-12-08 — M2.5 Invented fixture set
- Built: `tests/fixtures/attribution.toml`, 5 invented projects and 39 invented files, each with the reason why it is there: 11 clear, 21 ambiguous, 7 hard (D25). Covered: two projects at once, a client with two projects, names that only look right (`atlas` / `atlasbikes` / `atlas-old`), similar domains and repositories, away / locked / paused / private app, rescan finds, missing titles, downloads that finish after a project switch, accents.
- `evaluation/fixtures.py` loads them and runs any engine through the same replay and metrics as real files. It reports wrong answers, ambiguous files that were assigned, and clear files that were not. Misspelt keys are refused.
- Privacy: a test allows only the invented user `sam`, `.example` sites and `github.com/sam-dev`. From the real recordings only the general title formats were used (e.g. "... - Visual Studio Code").
- Tests: 707 passed, ruff, mypy and import contracts clean.
- Known limits: the expectations follow spec 5.6 and judgement, not real labels; correct a case when real data shows it is unrealistic. Sites and titles are simplified. The set is not run by `evaluate.py` yet.
- Next: M2.6 — baseline engine.

### 2026-12-08 — M2.4b Evaluation snapshots
- Built: `python -m magnet eval snapshot | list | delete NAME | delete --all` (D24). Copies go to `evaluation/recordings/` (git-ignored). Making one only reads the live database, so the engine keeps recording and needs no restart.
- `scripts\evaluate.py` and `scripts\replay.py` take `--snapshot NAME` or `--snapshot latest`. Labels for files newer than the snapshot are left out and counted; a saved run records which snapshot it used. A snapshot with an older table layout is migrated when used.
- Done-when checked by test: after retention cleared the live titles, replay on the snapshot gives the same inputs as before.
- Tried on real data with a temporary copy (deleted again): 9.2 MB, made in 0.2 s; 200 files rebuilt from it were identical to the live database. **No lasting snapshot exists yet: the user makes the first one**, before 2026-12-29, when the oldest titles (2026-11-29) reach 30 days.
- Tests: 695 passed, ruff, mypy and import contracts clean.
- Known limits: snapshots are not automatic; titles cleared before any snapshot was made are lost. A label for a project registered after the snapshot stops the evaluation and asks for a new snapshot.
- Next: M2.5 — anonymised fixture set.

### 2026-12-08 — M2.4 Metrics and evaluate.py
- Built: `evaluation/metrics.py` (precision, automatic rate, inbox rate and recall, inbox per active day, score bands, Wilson 95% range, breakdown by project, file type, evidence family and origin; counting rules in D23); `evaluation/evaluate.py` runs an engine over the recorded files and lists every wrong automatic decision with its reasons; `python scripts\evaluate.py [--engine NAME] [--save]`. Read-only toward the database.
- Saved runs go to `evaluation/runs/` (kept in git): public IDs, outcomes, scores, engine version and settings, no names, paths or titles. They carry digests of the labels, projects and files, so only runs on the same data get compared. A saved run is never overwritten.
- The precision target shows REACHED only with 85% precision, a lower bound of 80% and 200 checked judgements.
- Labelling now counts separate answers toward the 50 of GATE M2 (settles the open point of M2.2).
- Tried on real data with the only engine so far, which sends everything to the inbox: 74 files (38 separate questions), 7.4 inbox files per active day over 10 days. No labels yet, so no precision or recall. No run saved.
- Tests: 687 passed, ruff, mypy and import contracts clean.
- Known limits: precision needs labels and a deciding engine (M2.6). The labelling tool does not ask about files inside project folders, so their separate number stays empty for now. 38 questions are fewer than the 50 needed, so GATE M2 also needs more days of new files.
- Next: M2.4b — evaluation snapshots.

### 2026-12-08 — M2.3 Replay runner
- Built: `engine/inputs.py` rebuilds `AttributionInputs` for a recorded file as of its arrival (D22); `evaluation/replay.py` runs any engine over them and stops if the engine contradicts itself, signs with another version, names an unregistered project, or if a file is missing; `python scripts\replay.py` (`--labelled`, `--find TEXT`) shows what was known about each file. Read-only.
- Checked on real data: 74 files rebuilt in 4 s, 35 of them seen live. For 7 of 8 screenshots the rebuilt window equals the one saved live.
- **Recorder bug found through the 8th:** saving a screenshot again (edited in the Snipping Tool) replaced its captured window with the "Save As" dialog. Fixed: the window is taken only when the file is created. Replay ignores an origin window newer than the arrival, which covers the one old row. **The running engine gets the recorder fix at its next start** (not restarted, so the GATE M1 run stays uninterrupted).
- Tests: 671 passed, ruff, mypy and import contracts clean.
- Known limits: no learned associations or focus yet (M3). Titles older than 30 days are cleared; replay counts the affected files, snapshots (M2.4b) solve it. Files unpacked in a burst are found by a rescan, so their own arrival is not live (the 34 WhatsApp pictures).
- Next: M2.4 — metrics and `evaluate.py`.

### 2026-12-08 — M2.2 Labelling CLI
- Built: `python scripts\label.py` (logic in `magnet/evaluation/labels.py` and `label_cli.py`). Shows each file with arrival time, folder, download URL and the window in front; answer with a project number or `n`, plus skip, undo, show in folder (never opens the file). Saved after every answer, resumable; `--stats`, `--redo`, `--skip-folder`. Read-only toward the database.
- Asked about: new files that arrived outside project folders, without unfinished downloads (`.fdmdownload` etc.) and skipped folders. Files landing together in a subfolder are one question; they share a `group`, so M2.4 can count them as one judgement.
- Privacy: `evaluation/labels/labels.json` is for git and holds random IDs and times only. `skip_folders.txt` (real paths) is git-ignored. Skipped: `Desktop\lygia`, `Desktop\hallmark` (user, 2026-12-08).
- Real data: 74 files left to label in 38 questions (one is a batch of 34 WhatsApp pictures). Nothing labelled yet: that is the user's part.
- Tests: 654 passed, 1 skipped (real window hooks: the screen was locked). **mypy runs again** and is clean on all code since 2026-12-07 (2 annotations fixed in `engine/commands.py`).
- Open: the 50 files of GATE M2 should be 50 separate answers rather than 50 files, otherwise one zip decides the result. To settle at M2.4.
- Next: M2.3 — replay runner.

### 2026-12-07 — M2.1 Attribution interfaces
- Built: `attribution/types.py` — `AttributionInputs` (file as it arrived, projects, windows, file activity, learned associations, focus, settings), `Decision` (outcome, candidates with evidence, the four checks, engine version) and the `AttributionEngine` protocol (`version` + `decide`) that the baseline (M2.6) and the real engine (M3) both follow. Objects validate themselves: no future information in the inputs (D21), no contradictory decisions. Settings hold the spec §5.6 starting values.
- `OriginSource` and `AliasKind` moved from `database/models.py` to `core/observations.py` (re-exported), so attribution needs no database import.
- Import rule widened: attribution may not import the clock, config, disk, network, randomness or any other Magnet package except `core` data. Checked that it fails on a deliberate `import time`.
- Tests: full suite 646 passed, ruff and import contracts clean. mypy not run (blocked by Smart App Control). A first run had 2 engine tests fail because the laptop slept for hours in the middle of it; they pass awake.
- Known limits: types only, nothing decides yet. Recent-items links (spec family O) have no input field: they are not recorded with files yet; add both together in M3.7.
- Next: M2.2 — labelling CLI.

### 2026-12-07 — M2.0b Basic registry CLI
- Built: `python -m magnet project add | list | edit` (`projects/cli.py`, rules in `projects/registry.py`): names unique in any case, folders must exist and may not be a drive or contain a watched folder (so never the Desktop itself), alias kind guessed or given (`domain:…`), archive instead of delete; a refused request changes nothing. Works while the engine records (D20, `engine/commands.py`).
- `files.in_project_path` (D1a): set when a new file is recorded, and recomputed for all files whenever project folders change. Judged on where the file **arrived** (first event), so a file moved into a project later does not count.
- Tests: 617 passed (16 new), ruff and import contracts clean. mypy not run (blocked by Smart App Control).
- Live: engine restarted on the new code (database now at 0005; ended by force, so 1 more "crash" in the gate report that is not real). Registered through the running engine: Magnet (`Desktop\magnet`), Portfolio (`Desktop\project`), TRM Website (`Desktop\Technique Résistances Maroc`), names from the user's notes. 555 recorded files marked as arrived inside a project (72 new, 483 baseline).
- **Found:** of 6,642 new files outside those projects, 6,604 sit in three other Desktop folders (`cv portfolio mohamed bouamlat` 2,873, `lygia` 2,871, `hallmark` 860). Only 38 arrived in Downloads, Pictures or loose on the Desktop. Those are the interesting ones to label, and GATE M2 needs at least 50.
- User decision: `cv portfolio mohamed bouamlat` is a second folder of Portfolio (added; `Desktop/project` stays the main one). Open: `lygia` and `hallmark` (cloned from other people's repositories) are unregistered; proposal: the labelling tool (M2.2) skips them.
- Next: M2.1 — attribution interfaces.

### 2026-12-07 — M2.0a Basic registry tables
- Built: migration 0005 + models `ProjectRow`, `ProjectPathRow`, `ProjectAliasRow` (spec §9; differences in architecture §5). A folder belongs to one project only (case-insensitive, accents included), at most one primary folder per project, an alias may be shared by projects but not repeated within one, paths and aliases are deleted with their project.
- Tests: 8 new in `test_schema_projects.py` (up/down with data kept, each constraint). All non-`windows` tests pass; ruff clean. mypy not run (still blocked by Smart App Control). Migrated a temporary copy of the real database: row counts unchanged.
- The live database gets the tables at the engine's next start (it migrates itself).
- Known limits: nothing writes to these tables yet. Duplicate project names are not refused by the database; `magnet project add` (M2.0b) should check.
- Next: M2.0b — `magnet project add/list/edit`, register the 3 Desktop projects, back-fill `files.in_project_path`.

### 2026-12-07 — 7-day run reviewed; four fixes before GATE M1
- Run 2026-11-29 → 12-07: CPU 0.78 % of a core over 38 h (89 % battery), peak memory 90 MB, 0 files missed vs disk, 0 exclusion leaks.
- **Not continuous:** on 11-30 (08:45–20:53) and 12-02 (08:10–17:16) the engine never started. Smart App Control blocked SQLAlchemy's `_util_cy` `.pyd` at login (CodeIntegrity event 3077); under `pythonw` the error went nowhere and nothing retried. Window activity for those hours is lost; files were caught up later without context.
- Built: (1) pure-Python SQLAlchemy via an import finder (D19); (2) failed background starts → `logs/startup.log` + retry in a new process (D19), exit code 4 when an engine already runs; (3) `engine/session_log.py`: unclean ends are split into Windows shutdowns / power loss and real crashes, using the System event log and awake time since the last sign of life; failed starts are counted too (report + viewer); (4) `.fdmdownload` (Free Download Manager) is a temp download name.
- Real data: 16 starts = 1 clean stop, 12 ended by Windows, **2 crashes**: the autostart switch (11-29 14:10, known) and **11-29 21:20, unexplained**: the engine went silent while the PC stayed awake until sign-out at 22:47; no error in Magnet's log or Windows' logs. Restarting an engine that dies while running is still M6.6.
- M1.20b data: 18 of 25 live downloads have `HostUrl`; the other 7 are 6 files in subfolders (torrent contents, by the look of it) and 1 `.fdmdownload`. Recommendation: drop M1.20b (user to decide).
- Tests: 593 passed, ruff and import contracts clean. **mypy not run: Smart App Control now blocks its compiled module** (CI will run it). Real `pythonw` start with a broken config: attempts 1 and 2 logged, the second in a new process. Footprint (idle 1 / active 2.5 / after 0.5 min): steady 3.5 % (3.8 % on 11-29), 81 MB.
- Live engine restarted on the new code at about 08:54 by ending the process → the report will show 1 more crash that is not a real one.

### 2026-11-29 — Local viewer (`magnet view`), pulled forward from M5 at the user's request
- Built: `python -m magnet view` — read-only local web viewer for the 7-day run: **Overview** (recording state, uptime, health checks, counts, CPU/memory so far, latest new files, time per app today; refreshes every 30 s), **Files** (new files, or all incl. those that existed before Magnet; arrival time, folder, type, size, where it came from) + one file's history and origins, **Activity** (per day: time per app and a timeline of windows / idle / locked / asleep / paused / excluded), **Gate** (M1 gate checks; disk comparison on demand). `api/viewer_data.py` (queries on a `mode=ro` connection) + `api/viewer.py` (stdlib `http.server`, no new dependency, no JavaScript). Gate checks moved from the script to `engine/gate.py` (script now thin).
- Security: 127.0.0.1 only; per-run secret in the opening link → HttpOnly SameSite=Strict cookie, every request needs it; Host header must be 127.0.0.1/localhost (DNS rebinding); strict CSP, no framing, no referrer; every DB value HTML-escaped; request URLs not logged.
- Tests: 9 new (secret, foreign Host refused, every page renders with a `<script>` file name and an HTML window title escaped, file history/origin, activity segments, DB unchanged). Opened on the real data: all pages 200 in < 0.1 s.
- Known limits: not the M5 interface (no inbox, search, projects, editing). Stop it with Ctrl+C in its terminal.

### 2026-11-29 — M1.25 Gate measurements set up; 7-day run started
- Built: the engine logs its own CPU-seconds, memory and power source every 10 min to `<data_dir>/footprint.jsonl` (D18 is judged on this); `scripts/gate_report.py` (read-only, no lock, counts only): engine starts / clean stops / crashes, average CPU % of one core over running time (sleep gaps and restarts excluded), peak memory, battery share, files on disk vs present records now (missed files), stored context rows an exclusion should have stripped (must be 0), live downloads with / without HostUrl and ReferrerUrl (decides M1.20b), NTFS last-access setting.
- **Date accessed (M1.25 question): last-access updates are ENABLED on this PC** (`DisableLastAccess = 2`, System Managed) → Magnet's reads (file head, Zone stream, EXIF) update "Date accessed", once for every existing file at the first-start baseline, then for each new file. Storage Sense is on but its Downloads cleanup is "never", so nothing gets kept or deleted because of it. Fix options for M6: open with last-access preservation (`SetFileTime` with 0xFFFFFFFF on the handle) — decide then.
- User go-ahead (2026-11-29): start recording on the real machine for the 7-day run.
- Tests: unit test for the footprint average (sleep gap and restart excluded); engine integration tests pass; ruff + mypy clean.
- **Bug found at the first real start:** 1,356 of the 3,063 baseline files got a second `created` event from a rescan. Cause: with last-access updates on, Magnet's own reads were reported by the watcher as changes (watchdog's default filter includes last-access, attributes, security) → bursts → rescans that ran while the baseline was still queued. Fixes: the watcher listens only to name / size / write-time / creation changes; `record_present` adds no event when a present record at the same path and identity has the same size and modified time (only `last_seen_at` moves). Unit test + the ORM-equivalence property test updated. The 1,356 duplicate events stay in the live DB (baseline files only: never attributed, not in metrics).
- Tests: 564 passed (unit, integration, windows), ruff + mypy clean.
- **Autostart (user OK, 2026-11-29):** shortcut `Magnet engine.lnk` in the user's Startup folder → `backend\.venv\Scripts\pythonw.exe -m magnet run` (no console window; logs in `%LOCALAPPDATA%\Magnet\logs`). Verified by starting the engine from the shortcut. To stop it: end `pythonw.exe` in Task Manager (not a clean stop) — a proper stop command comes with the launcher (D7). To remove autostart: delete the shortcut. Note: switching from the terminal copy to the shortcut ended the first engine without a clean stop → the gate report will show **1 crash** that is not a real one.
- Next: let it run 7 days; run `python scripts\gate_report.py` daily-ish; then GATE M1.

### 2026-11-29 — M1.24 follow-up: strict CPU target (D18)
- User decision: CPU target = **< 2 % of one logical CPU** (D18).
- Built: `record_present` in plain SQL (ORM was ~4.8 ms CPU per file vs ~0.6 ms SQLite work); property test against the old ORM version (random histories, out-of-order times, mixed batches; a deliberately broken `exif` update was caught). `footprint.py` now marks a run **not valid** when samples are > 10 s apart (the laptop slept during one run, which made it look like a pass at 1.4 %).
- Result (short run: idle 1 min, active 2.5 min, after 0.5 min; battery; valid): idle **0.6 %**, active **5.3 %**, steady average **3.8 % → still FAIL**; memory 82 MB pass. The synthetic active load is ~8 file events/s sustained, far above normal use.
- Tests: 533 unit tests pass, ruff + mypy clean (full check incl. integration not re-run after the SQL change).
- Decision (user): **judge the CPU target on the 7-day run** (GATE M1); the synthetic run stays as a regression check. If the real run fails, cut per-file CPU then (file-head read, identity, Zone stream, watcher).
- Next: M1.25 / the 7-day run.

### 2026-11-29 — M1.24 Footprint check
- Built:
  - `core/procstats.py` — CPU time and memory of any process via `GetProcessTimes` / `GetProcessMemoryInfo` (ctypes, no dependency); `cpu_percent` per core and per machine; `power_source()` (AC / battery).
  - `scripts/footprint.py` — runs the real engine (`python -m magnet run`) as a child process with a temp data dir and a temp watched folder (2,000 seeded files), samples it every second through phases: **startup** (until the backlog is written), **idle** 3 min, **active** 5 min (2 new files/s, a Firefox-style `.part` download every 5 s, edits, deletes, one 300-file burst), **after** 1 min. Also measures create+write+close latency of small files before vs during. Stops the engine with Ctrl+Break and checks the clean stop. `--rescan-s 60` = stress run; `--real-folders` = watch the real known folders (not run yet — needs your OK). Temp folder (including real window titles) deleted afterwards.
  - `magnet run` stops cleanly on Ctrl+Break (another process's `CTRL_BREAK_EVENT`); before, Windows killed it with no clean stop.
- **Bugs found by the measurement:**
  1. **A burst never ended while there was any steady activity in the same top-level folder** (it ended only after 2 s of total silence). Ordinary saving beside a burst (2–3 events/s) kept it alive: in the first run 160 of 300 new files and 17 of 30 downloads were recorded only by a later rescan — up to 15 min late, with the rescan's time and no live context. Fix: while bursting, count events per 2 s window; the burst ends when a window is back to ordinary activity (≤ 10 events = threshold / 5). After the fix 262/300 were live (the rest arrived during the burst itself and are picked up by its rescan, as designed).
  2. **A rescan reaching the stability gate before the watcher's held event labelled a live arrival as `rescan`** — such a screenshot would have lost its window context (context is only added to live arrivals). Arrival time was already kept (earliest wins). Fix: when events merge in the gate, the watcher's source wins.
  - With both fixed, the 60 s stress run settles its startup in 30 s (was 536 s) and writes 3,447 file events (was 5,196 — the extra ones were repeated rescan finds).
- Results (14 logical CPUs, Python 3.12; per core = 100 % is one logical CPU fully busy; machine = what Task Manager shows):

  | run | power | idle CPU core / machine | active CPU core / machine | steady avg core / machine | peak memory (WS) | private |
  |---|---|---|---|---|---|---|
  | before fixes, rescan 15 min | AC* | 0.34 % / 0.02 % | 2.8 % / 0.20 % | 3.2 % / 0.23 % | 82 MB | 64 MB |
  | after fixes, rescan 15 min | battery | 4.6 % / 0.33 % | 4.8 % / 0.34 % | 4.7 % / 0.33 % | 83 MB | 65 MB |
  | after fixes, stress (rescan 60 s) | battery | 1.2 % / 0.09 % | 6.6 % / 0.47 % | 4.6 % / 0.33 % | 83 MB | 67 MB |

  \*power source not recorded for that run (the script records it from now on); the same work cost several times more CPU-seconds on battery, so per-core figures depend on the power state. A thread-by-thread profile of an idle engine (AC, rescan 15 min) gave 0.7 % of one core in total, the gate tick (0.18 %) and status writes (0.13 %) on top.
  Startup with 2,000 existing files: 20–30 s at 40–100 % of one core (once per first start / large catch-up). File operations: small-file create+write+close median 1.7 → 2.0 ms, p95 2.3 → 3.1 ms with the engine busy — no noticeable delay. Every run: clean stop, 0 collector errors, 0 writer failures, 0 overflows.
- **Verdict:** memory **pass** (83 MB vs 150). CPU: **pass** if the target means Task Manager's whole-machine figure (0.33 %, 6× under); **fail** on the strict one-core reading (4.6–4.7 % on battery under a synthetic load far heavier than real use; 0.3–1.2 % idle). The spec doesn't say which — **your call**; the real answer for GATE M1 comes from the 7-day run on real use.
- Files changed: backend/magnet/core/procstats.py, backend/scripts/footprint.py, backend/magnet/cli.py, backend/magnet/collectors/file_watcher.py, backend/magnet/files/stability.py, backend/tests/unit/test_{procstats,file_watcher,stability}.py, docs/*
- Tests run: `scripts\check.py` — **560 passed** (12 new: sampler on own and child process, exit detection, CPU maths, summary/verdict; burst ends when activity calms, heavy 50 files/s stream stays one burst; rescan-then-watcher merge counts as live, rescan+startup stays non-live), ruff, mypy, import contracts, coverage ok. Then the three footprint runs above (~10 min each).
- Gate status: n/a (GATE M1 measures on the 7-day run)
- Known limits: synthetic load only — the real-folder run (`--real-folders`, real Desktop/Downloads catch-up) waits for your OK. Rescans and hashing don't yet pause during heavy user activity (spec §2.8); rescans run at background priority only.
- Next: your decision on the CPU reading; then M1.25 / the 7-day run.

### 2026-11-29 — M1.23 `magnet status`
- Built:
  - `engine/health.py` — the engine publishes a health snapshot to `<data_dir>/status.json` (atomic replace) at start, every 10 s (`magnet-status` thread) and once at stop (`stopped`, `clean_stop`): per component alive flag + counters + last error (writer, window collector + hooks, idle, file watcher, rescanner, stability gate, download tracker, pipeline, retention), every periodic thread (alive, runs, errors), watched folder roots, catch-up result. No window titles, no observed file paths. Stand-in for the localhost API (D8), which doesn't exist yet; the same snapshot becomes its status endpoint later.
  - `engine/status_report.py` + `python -m magnet status [--json]` — **read-only and lock-free** (never takes `magnet.lock`, so it cannot make an engine starting at that instant fail; opens `magnet.db` with `mode=ro`). Engine state: never run / running / stopped (cleanly or after a failed start) / **not responding** (snapshot older than 3 intervals without a stop mark, or a heartbeat but no status file). Checks: error = engine not running, a component or thread stopped, heartbeat stale > 3 min while running, DB unreadable; warn = errors counted while running, writer backlog ≥ 1,000, watched folder missing, pause file corrupt. DB facts: revision, heartbeat, last clean stop, files (missing, baseline), file events and context rows in the last 24 h, titles cleared by retention, origins by source. Pause state shown. Exit **0 healthy, 3 unhealthy** (usable from a scheduled check during the 7-day run). Plain ASCII output.
  - `PeriodicThread.name`.
- Bugs found: (1) the snapshot called `WriteQueue.pending` without `()` — every status write would have failed (caught by the engine integration test; mypy can't see it inside a `dict[str, Any]`); (2) em dashes printed as `?` when output is piped (console code page) → ASCII.
- Files changed: backend/magnet/engine/{health,status_report,engine}.py, backend/magnet/collectors/periodic.py, backend/magnet/cli.py, backend/tests/unit/test_status_report.py, backend/tests/integration/test_engine.py, docs/*
- Tests run: `scripts\check.py` — pytest **550 passed** (17 new), ruff, mypy, import contracts, coverage ok. Unit (fake clock): never run; running + healthy; snapshot 29 s old = running, 31 s = not responding; stopped cleanly / failed start; heartbeat without status file; corrupt status file; dead component + dead thread → errors; errors/backlog/missing folder → warnings only; pause (indefinite / timed) and corrupt pause file; DB counts on a real migrated DB; stale heartbeat; unreadable DB; the report leaves `magnet.db` byte-identical and takes no lock; CLI exit codes + `--json`. **Integration: real engine (simulated Windows APIs) → report `running`, ok, all 10 components listed, no titles in `status.json`; after stop → `stopped cleanly`.** Live: `python -m magnet status` on this machine → "never run", exit 3, `%LOCALAPPDATA%\Magnet` not created.
- Gate status: n/a
- Known limits: the window collector's check is liveness + error counters (a hook that silently stops delivering is covered by the poll, counted as `poll catches`). A paused engine counts as healthy. "Stopped" is reported as an error by design (for the 7-day run, not running = problem).
- Next: M1.24 — footprint check.

### 2026-11-29 — M1.22 Title retention
- Built:
  - `privacy/retention.py` — `RetentionJob.run()` clears every window title older than `title_retention_days` (default 30; strictly older than the cutoff): `context_log.window_title` → NULL + `title_redacted = 1` (process, times, flags kept); the screenshot-context title in `file_origins.raw_json` → `window_title: null`, `title_redacted: true` (app kept). Batches of 2,000 through the single writer, looped until nothing is left.
  - Screenshot context now stores `context_at_ms`; retention ages from it, else from the file's arrival time.
  - Migration **0004**: partial index `ix_context_log_titled_ts` (`WHERE window_title IS NOT NULL`) so each pass visits only rows still holding a title.
  - **Really gone from disk**: connections run with `PRAGMA secure_delete=ON` (freed bytes zeroed), and after a pass that changed rows the WAL is checkpointed and truncated.
  - Engine: runs once at start, then hourly (`magnet-retention` thread); `parts.retention` exposes the last result for `magnet status`.
- Bug found by the tests: one malformed `raw_json` made `json_extract` raise and would have **stopped the job for good** → `CASE json_valid(...)`; corrupt raw data is dropped once past retention.
- Files changed: backend/magnet/privacy/retention.py, backend/magnet/database/{engine,models}.py, migrations/versions/0004_context_log_titled_index.py, backend/magnet/engine/{engine,pipeline}.py, backend/tests/unit/test_retention.py, backend/tests/integration/test_engine.py, docs/*
- Tests run: `scripts\check.py` — pytest **533 passed** (12 new), mypy, import contracts, coverage ok (retention.py 98%). **Fake clock ("done when"): rows at 29 / exactly 30 / 31 days → only the 31-day one cleared; +1 ms → the 30-day one; +1 day → the rest; then nothing (idempotent).** Also: untitled/excluded rows untouched, 7-day setting, 25 rows in batches of 10, screenshot titles aged by context time vs arrival, corrupt JSON doesn't block others, zone origins untouched, and a marker title is absent from the bytes of `magnet.db` and its WAL after the pass. Engine integration: a 31-day-old title present before start is cleared on start, fresh titles kept.
- Gate status: n/a
- Known limits: D2a parts for explanations (M3.10) and FTS (M4.1) still to add — noted on those roadmap tasks. Log files are not scrubbed (titles are only logged with `debug_sensitive_logging`). A DB copy or eval snapshot made before a pass keeps its titles (D2: snapshots are separate and deletable).
- Next: M1.23 — `magnet status`.

### 2026-11-28 — M1.21 Engine main loop
- Built:
  - `database/repositories/files.py` — one write command per file change: `record_present` (find by **identity first**, then `path_key`; a known identity at a new path becomes a `moved` event — follows files moved while Magnet wasn't looking; replace-saves take the new identity), `record_moved` (falls back to a new record if the old path is unknown), `record_deleted` (status `missing`, never deleted), `present_under` (index-friendly prefix range on `path_key`); origins upserted one row per source.
  - Migration **0003**: `files.baseline` (D17) and indexed `files.path_key` (Python `casefold`, backfilled) — because SQLite's `lower()` folds only ASCII.
  - `engine/pipeline.py` — `FilePipeline.handle()`: burst → nothing (rescan follows); pause → dropped (D14); excluded path → dropped (moved *into* an excluded place → old record marked missing); then metadata, identity, Zone.Identifier (with download start when the file came through a temp name), EXIF for images, screenshot context for live screenshots — none of the reads for OneDrive online-only files; then **one** write (record + event + origins). Correlation ID per file; never raises.
  - `engine/engine.py` — `MagnetEngine.start()` in dependency order (lock → migrate → writer → exclusions/pause/history → `engine_start` + heartbeat → folders → gate/tracker/pipeline → watcher **before** catch-up → rescanner → window collector (poll + hooks) → idle → housekeeping 1 s, heartbeat 60 s); `stop()` in reverse, each step guarded, `engine_stop` marker and clean-stop time recorded, lock released. A failed start unwinds what started. Windows APIs injectable. `DbKnownFiles` for rescans/catch-up.
  - `ContextSink(on_stored=…)` feeds the screenshot history with exactly what is stored; `magnet run` CLI.
- Bugs found while wiring: (1) rescans would have reported **every** recorded file as modified — the DB stores modified time in ms, the disk in ns → compare at ms; (2) path matching would have failed for non-ASCII upper case → `path_key`; (3) **short pauses left no `paused` marker** (housekeeping every 5 s) → 1 s.
- Files changed: backend/magnet/engine/{__init__,engine,pipeline}.py, backend/magnet/database/repositories/files.py, backend/magnet/database/models.py, migrations/versions/0003_files_baseline_flag_and_path_key.py, backend/magnet/collectors/{context_sink,rescan}.py, backend/magnet/cli.py, backend/tests/unit/test_files_repo.py, test_pipeline.py, backend/tests/integration/test_engine.py, docs/*
- Tests run: `scripts\check.py` all ok — **521 passed** (23 new). Repository (10): create/modify, identity follows a move, `ÉCOLE` = `école`, replace-save identity, missing not deleted, back again, moves, origins upsert, flags, prefix query (`DesktopOld` excluded). Pipeline (9): zone + download start, EXIF, placeholder not read, delete/move, moved into excluded folder, exclusions, pause, vanished/burst/errors, startup/baseline. **Engine integration (4, real disk + real SQLite, simulated window/input/folder lookups): existing file → baseline; a new download with Zone.Identifier → `files` + `file_events` (created, watcher) + `file_origins` (zone 3, referrer) rows; engine_start/poll/engine_stop markers, clean stop, lock released; screenshot → origin with the VS Code project window although Firefox was in front by processing time; restart → file added while off recorded as arrived-while-not-running, `.kdbx` exclusion added while off honoured, file written during a pause not recorded live and found on the next start, paused/unpaused markers stored; a second engine refused while one runs.** 0 failures in 3 repeated runs. Coverage: pipeline 99%, files repo 99%, engine 80% (uncovered: start-failure unwinding, real hooks, Ctrl+C loop). The real `%LOCALAPPDATA%\Magnet` was never created — nothing has run on the user's real files yet.
- Gate status: n/a
- Known limits: attribution not wired yet (M3). Retention (M1.22) and `magnet status` (M1.23) still to do before the 7-day run.
- Next: M1.22 — retention.


### 2026-11-28 — M1.20 dropped
- User stopped M1.20 at the start: **"I don't use Edge, I use only Firefox."** The Chrome/Edge history reader is removed from V1; the one uncommitted helper (a full-sharing file copy) was reverted, nothing else had been written. environment.md and roadmap.md corrected (Edge: installed, not used). Firefox history (M1.20b) stays deferred until the 7-day run.
- Next: M1.21 — engine main loop.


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

### 2026-11-28 — M1.19 Screenshot context
- Built: `origin/screenshot.py` — `is_screenshot(path, folders)`: image in the Screenshots known folder, or named like common tools name screenshots (English/French/German Windows, macOS-style, Snip, ShareX — the broad ShareX pattern only inside a `ShareX` folder). `ForegroundHistory` (thread-safe, bounded 30 min / 5,000 items) fed with stored, privacy-filtered window and session observations; `context_at(ts)` → the window in front **at the file's arrival time**, skipping known screenshot tools (Snipping Tool, Win+Shift+S overlay, ShareX, Greenshot, Lightshot, …) and reporting which tool was skipped; **no context** if at that moment the screen was locked, the machine asleep, recording paused, an excluded app in front, or nothing seen since an unlock.
- Files changed: backend/magnet/origin/screenshot.py, backend/tests/unit/test_screenshot.py, backend/tests/integration/test_screenshot_context.py, docs/*
- Tests run: `scripts\check.py` all ok — **498 passed** (24 new). Detection (10 paths incl. French name, ShareX folder vs look-alike elsewhere, non-image in Screenshots); window at arrival; a later switch doesn't change the answer; title change; Snipping overlay and ShareX + editor skipped; lock / sleep / pause → none; after unlock waits for a window event; excluded window → none; bounded history; idle ignored. **Integration ("done when"): real watcher → tracker → gate on a temp `Pictures\Screenshots`; VS Code in front when `Screenshot 2026-11-28 140322.png` is written, user switches to Firefox while the file is still being processed → context is the VS Code project window; a holiday photo is not treated as a screenshot. 0 failures in 5 repeated runs.** screenshot.py coverage 100%.
- Live check (counts only): real Screenshots folder — 78 of 79 files detected; the 79th is `desktop.ini`. No false positives in Pictures, Downloads or Desktop.
- Gate status: n/a
- Known limits: the stored context includes a window title → title retention must scrub `file_origins.raw_json` too (added to M1.22). Screenshots saved by an unknown tool, outside Screenshots and with an ordinary name, are treated as plain images (still get direct-context evidence in M3).
- Next: M1.20 (Edge/Chrome history, opt-in, lower priority) — or straight to M1.21, the engine main loop that wires M1.1–M1.19 together.

### 2026-11-28 — M1.18 EXIF
- Built: `origin/exif.py` — bounded parser, no dependency: reads ≤ 256 KB via the full-sharing reader; finds the TIFF/EXIF block in JPEG (APP1, stops at start-of-scan), TIFF, PNG (`eXIf`, before IDAT) and WebP (`EXIF` chunk); reads IFD0 (Make, Model, Software, DateTime, Exif pointer) and the Exif IFD (DateTimeOriginal → Digitized → IFD0 DateTime; OffsetTimeOriginal/OffsetTime). `ExifInfo`: capture_ms (UTC), capture_local, tz_known, make, model, software, `device`, `looks_like_camera_photo`. Exact UTC when an offset tag exists, else the machine's zone (tz_known False). Rejects unset camera clocks (0000 / 1970 / 1980). Guards: bounds-checked pointers, ≤ 512 entries per IFD, strings ≤ 256 chars, only the Exif sub-IFD followed (no chains to loop on); never raises.
- Files changed: backend/magnet/origin/exif.py, backend/tests/unit/test_exif.py, docs/*
- Tests run: `scripts\check.py` all ok — **474 passed** (27 new). Fixture images built byte-by-byte: phone photo in JPEG/PNG/WebP/TIFF × little/big-endian (8 cases, exact UTC from +01:00); device naming; no offset → local zone; −05:30; IFD0 DateTime fallback; Photoshop export (software, no device → not a camera photo); 4 broken/unset clocks; 7 no-EXIF/corrupt inputs; out-of-range pointer skipped without losing other tags; over-long strings capped; reading a 2 MB file from disk. Coverage 87%.
- **Independent verification on real images:** for all 16 images in Downloads, Windows' own .NET `System.Drawing` and Magnet's parser read the same DateTimeOriginal and Model — **16/16 agree, 0 disagreements** (counts only printed). Census: Pictures 80 images (screenshots, no EXIF, as expected); Downloads 16 images, 6 with EXIF, 4 camera photos, 1 with an exact time zone.
- Gate status: n/a
- Known limits: HEIC/AVIF EXIF (inside ISO-BMFF item boxes) not parsed in V1 — iPhone HEIC photos would get no capture time. EXIF in the first 256 KB only (always true for JPEG APP1; very large preceding chunks in PNG/WebP would be missed).
- Next: M1.19 — screenshot context.

### 2026-11-28 — M1.17 Recent items (.lnk)
- Built:
  - `origin/shell_link.py` — pure-Python parser for the part of [MS-SHLLINK] Magnet needs: header + CLSID check, ItemIDList (kept raw), LinkInfo local base path (ANSI or Unicode) + common path suffix, network share + suffix, StringData working dir + relative path. Malformed input → None, never raises. `resolve_id_list()` → `SHGetPathFromIDListW` (typed ctypes) for shortcuts that hold only an ID list.
  - `origin/recent_items.py` — `recent_folder()` (FOLDERID_Recent, %APPDATA% fallback), `read_recent(folder, since_ms)` (top-level `.lnk` only, read with the full-sharing reader, newest first, the shortcut's mtime ≈ when the file was last opened), `find_by_name()` (title name → candidate full paths; several = ambiguous, caller must not guess).
- Decision (architecture open item): no new dependency — own parser + shell API.
- Census of the user's Recent folder (counts only): 171 shortcuts, read in ~0.4 s; **120 resolve to a path, 101 inside watched folders**, 65 opened in the last 7 days, 89 targets still exist. The 51 that don't resolve were investigated: **50 are web-page shortcuts (shell "Internet" namespace) and 1 is Windows 11's virtual Home view — none are files**, so every file entry resolves.
- Mistake caught: my inline helper script again wrote raw NUL bytes into source (`b"\x00\x00"`); fixed at byte level, re-scanned all sources (clean). From now on code with byte escapes is written with the file tools, not inline scripts.
- Files changed: backend/magnet/origin/shell_link.py, recent_items.py, backend/tests/unit/test_recent_items.py, docs/*
- Tests run: `scripts\check.py` — **447 passed** (21 new; then a one-word lint fix, ruff/format clean, the file's 21 tests re-run). Synthetic `.lnk` built byte-by-byte: local ANSI, Unicode preferred, base + suffix, network share, working dir + relative path, 5 malformed inputs, targetless link. Recent reading: newest first, `since` filter, broken/non-`.lnk`/subfolder ignored, missing folder, ambiguity flagged, `%APPDATA%` fallback. **Real Windows:** shortcuts created by `WScript.Shell` for 3 names (spaces, accents, en dash, parentheses) resolve exactly; a real ItemIDList from `ILCreateFromPathW` resolves back to its path; an Internet-namespace ID list → None; real Recent folder found. Coverage shell_link 93%, recent_items 88%.
- Gate status: n/a
- Known limits: per-app jump lists (`AutomaticDestinations`) are V2. Recent items contain everything the user opened — exclusions must be applied by the consumer (attribution, M3) before anything is stored.
- Next: M1.18 — EXIF capture time and device.

### 2026-11-28 — M1.16 Zone.Identifier reader
- Built: `origin/zone_identifier.py` — `read_zone_identifier(path) -> ZoneInfo | None` (never raises): opens `path:Zone.Identifier` read-only with full sharing (read/write/delete), reads ≤ 64 KB, closes; `parse()` (case-insensitive INI, keeps every field, tolerant of junk), `decode()` (UTF-8, UTF-8 BOM, UTF-16 BOM, cp1252 fallback). `ZoneInfo`: zone_id + name, host_url, referrer_url, has_url, fields. Never writes or strips the stream.
- Files changed: backend/magnet/origin/zone_identifier.py, backend/tests/unit/test_zone_identifier.py, docs/*
- Tests run: `scripts\check.py` all ok — **426 passed** (19 new). Parsing: Chromium-style full stream, bare `ZoneId` only, case/extra fields (`LastWriterPackageFamilyName`, `AppZoneId`), URLs containing `=` and `%`, 4 unusable texts, non-numeric zone, empty values, 3 encodings, cp1252. **Real streams (Windows):** read a real ADS; no stream / missing file → None; **20 reads leave the file, the stream and the modified time identical (SHA-256)**; Unicode path; another process deleted the file while Magnet was reading its stream in a loop — 0 errors. Coverage 94%.
- **Census of the user's Downloads** (counts only — no names, no URLs): 67 files, 41 with a Zone.Identifier (all ZoneId 3), **36 with HostUrl (88%)**, 23 also with ReferrerUrl, 5 zone only.
- **Firefox check:** the user saved two test files (normal + private window), but they could not be found in Downloads, Documents (Firefox's `browser.download.lastDir`), Desktop, Pictures or OneDrive. I read only Firefox's download-folder prefs; I did **not** read its download history (that's the opt-in M1.20b is about). **User decision: defer M1.20b; decide from the 7-day run** (new task M1.25 measures it).
- **Finding:** reading a file's first bytes or its stream updates its *Date accessed* (last-access updates are enabled on this PC) — every Downloads file showed "accessed 3 min ago" after the census. Content and modified time never change. Avoiding it would need `FILE_WRITE_ATTRIBUTES` + `SetFileTime(-1)`, i.e. a write-capable handle on user files; recorded for a decision in M6 (M1.25 note).
- Gate status: n/a
- Next: M1.17 — Recent items (.lnk).

### 2026-11-28 — M1.15 Startup catch-up
- Built:
  - `collectors/startup.py` — `catch_up(roots, known, emit, clock, last_run_ms, tracker)`: first run → every existing file as `source="baseline"` (D17); later runs → disk vs record diff as `source="startup"`; temporary downloads found at startup are fed to the `DownloadTracker` first so a `.part` + Firefox placeholder are recognised at once. `find_temp_downloads()`.
  - `database/repositories/engine_state.py` — heartbeat / clean-stop times, `last_run_ms()` (later of the two), `stopped_cleanly()`; corrupt values read as unknown.
  - `rescan.diff()` takes a `source`.
  - Stability gate: the "identical to last release = echo" rule now covers `created` too (watcher and catch-up can both report a file arriving at startup).
- **Production bug found and fixed:** the catch-up's summary log used `extra={"created": …}`; `created` is a reserved LogRecord field, so the log call raises `KeyError` — the engine's startup would have crashed on its own log line. It only surfaced because test order left logging at INFO. Fixes: renamed fields; **every test now runs with all log levels enabled** (conftest, via `setLevel` so the level cache is cleared) so log calls are always exercised; a guard test scans all source for reserved names in `extra` (and a self-test proving the scanner flags one). 407 tests pass with logging fully on.
- Files changed: backend/magnet/collectors/startup.py, rescan.py, backend/magnet/database/repositories/engine_state.py, backend/magnet/files/stability.py, backend/tests/conftest.py, backend/tests/unit/test_startup.py, test_log_fields.py, test_stability.py, backend/tests/integration/test_startup_restart.py, docs/*
- Tests run: `scripts\check.py` all ok — **407 passed** (13 new). First run → baseline only; nothing changed → nothing; changes while stopped → exactly created/modified/deleted as `startup`; several roots; download in progress at startup (placeholder pending, completion yields the real file); temp-file finder respects skip list; emit errors don't stop catch-up; engine_state run/crash/clean-stop sequence; corrupt value; same file reported twice → one. **Integration — the task's "done when": a mini engine (real watcher + tracker + gate, real `engine_state` table) starts (baseline), sees a live file, stops cleanly; while off a file is added, one edited, one deleted; on restart exactly those three come back as `startup`, no second baseline, live watching resumes, clean stop recorded.** Real-disk suites 0 failures in 5 repeated runs. startup.py and engine_state.py coverage 100%.
- Gate status: n/a
- Known limits: the heartbeat writer and the real `KnownFiles` from the database are wired in M1.21; files arriving while paused at startup are dropped by the sink and found by the next rescan (D14).
- Next: M1.16 — Zone.Identifier reader; download a file with Firefox and record exactly what it writes.

### 2026-11-28 — M1.14 Overflow detection + 15-min rescan
- Built:
  - `collectors/rescan.py` — `scan_tree()` (scandir metadata only, same filters as the watcher + temp download names, never follows symlinks **or junctions**); `diff()` disk vs recorded → `created` / `modified` / `deleted` with `source="rescan"`; `Rescanner`: de-duplicated request queue (a wider pending request absorbs narrower ones), `request_all()`, `on_events_lost(root)`, worker thread at **Windows background priority**, full rescan every `rescan_interval_s` (900). `KnownFiles` protocol (DB in M1.21) + `SnapshotKnownFiles`.
  - `FileWatcher` handles watchdog's `events_lost` (its Windows buffer-overflow signal): counts `overflows`, calls `on_events_lost(root)`.
  - `FileObservation.source` ("watcher" / "rescan" / "startup").
- Bugs found by the tests and fixed: (1) **the rescan walked through a junction** to a folder outside the watched tree (Python doesn't count junctions as symlinks) → explicit `is_junction()` skip; (2) **lowering thread priority silently failed** — untyped ctypes passed the pseudo-handle −2 as a 32-bit int → ERROR_INVALID_HANDLE; types declared. Checked every other ctypes call: all already typed.
- Live measurement: full rescan of Desktop + Downloads + Pictures = 2,941 files in ~0.3 s.
- Files changed: backend/magnet/collectors/rescan.py, file_watcher.py, backend/magnet/core/observations.py, backend/magnet/core/config.py, backend/tests/unit/test_rescan.py, backend/tests/integration/test_overflow_rescan.py, docs/*
- Tests run: `scripts\check.py` all ok — **394 passed** (16 new). Filters match the watcher; junction not followed (real `CreateJunction`); diff incl. case-insensitive paths; **changes made while nobody listened (edit, delete, 2 new files) → exactly 4 observations, untouched files none**; nothing missed → nothing emitted; 300-file burst subtree rescan; request de-duplication; events-lost → root queued; errors counted; thread serves requests and periodic full scans; background priority applies; rescan never opens files. **Integration:** 25 files the real watcher never saw + a lost-events notification through the watcher's real handler → all 25 found, all `source="rescan"`, overflow counted. rescan.py coverage 96%.
- Gate status: n/a
- Known limits: a real Windows buffer overflow is simulated via watchdog's own `EventsLostEvent` (forcing a genuine overflow is not reliable in a test). `KnownFiles` from the database comes with M1.21; pause interaction (D14) works through the sink then.
- Next: M1.15 — startup catch-up.

### 2026-11-28 — M1.13 Metadata
- Built:
  - `files/filetypes.py` (pure) — 14 categories (image, pdf, document, spreadsheet, presentation, archive, video, audio, code, design, executable, font, database, other); extension table; `sniff()` recognises ~25 signatures from ≤ 16 bytes (PNG, JPEG, GIF, WebP, TIFF, HEIF, PDF, ZIP family, OLE2, 7z, RAR, gzip, MP4/MOV, Matroska, MP3, WAV, OGG, FLAC, AVI, PE/EXE, SQLite, WOFF, PSD); `classify()` → category, extension, signature, `confirmed`, `mismatch`. ZIP/OLE containers confirm their families (docx/xlsx/pptx/… and doc/xls/ppt/msi). The bytes win over a known extension they contradict (a PDF named `.png` → pdf, mismatch); an unknown extension just takes the bytes' type.
  - `files/metadata.py` — `read_metadata(path)`: size, created / modified (ms), type; reads **16 bytes only**, via a `CreateFileW` handle with full sharing incl. delete, closed at once; empty files and OneDrive online-only files are never read.
- Bugs found on the user's real folders (census printing only counts, no names):
  - **False "online-only" on 26 normal downloads**: attribute 0x40000 is both `RECALL_ON_OPEN` and `FILE_ATTRIBUTE_EA`; these files have extended attributes (likely Smart App Control). Dropped that bit; type confirmations in Downloads went from 41 to 63 of 67.
  - **False "mismatch" on a `.winmd`** (a real PE file with an extension Magnet doesn't list) → mismatch is now reserved for known extensions.
  - My own tooling wrote raw 0x90/NUL bytes into a test file instead of escape text; fixed and added a scan of all sources for control bytes (none left).
- Live census: Downloads 67 files in ~14–190 ms, 63 confirmed by bytes, 0 mismatches, 0 online-only; Screenshots 78/79 confirmed; Desktop 7 files.
- Files changed: backend/magnet/files/filetypes.py, metadata.py, backend/tests/unit/test_metadata.py, docs/*
- Tests run: `scripts\check.py` — **378 passed** (51 new; then a type-annotation-only fix, after which mypy/ruff re-run clean). 28-type fixture set built from real formats (zipfile Office containers, sqlite3, gzip, real headers); 4 disguised files (PDF as `.png`, EXE as `.txt`, ZIP as `.pdf`, `.jpg.exe`); no extension; unknown extension (`.winmd`); empty file not read; placeholder not read; attribute cases incl. 0x40020 = not a placeholder; only 16 bytes read of a 1 MB file; timestamps; missing/directory; Unicode. **Windows:** another process deleted a 1 MB file while Magnet read its header in a loop — delete succeeded, 0 errors; a file locked with share mode 0 still gets metadata (type from extension). Coverage filetypes 93%, metadata 97%.
- Gate status: n/a
- Known limits: EXIF capture time is M1.18. Text-based formats (txt, md, csv, code, svg) can't be confirmed by bytes — extension only.
- Next: M1.14 — overflow detection + 15-min rescan (also finds files that arrived during a pause, D14).

### 2026-11-28 — M1.12 File identity at first sight
- Built: `files/identity.py` — `get_identity(path) -> FileIdentity | None` (never raises): opens with `FILE_READ_ATTRIBUTES` only, share read+write+delete, `FILE_FLAG_BACKUP_SEMANTICS`, closes immediately; `GetFileInformationByHandleEx(FileIdInfo)` → 64-bit volume serial + 128-bit file ID, fallback `GetFileInformationByHandle` → 32-bit serial + 64-bit index widened to 16 bytes; `method` recorded. `volume_serial_for_db` / `from_db` map the unsigned 64-bit serial into SQLite's signed INTEGER reversibly. Non-Windows `stat` fallback only so tests import anywhere.
- Files changed: backend/magnet/files/identity.py, backend/tests/unit/test_identity.py, docs/*
- Tests run: `scripts\check.py` all ok — **327 passed** (18 new). Any OS: serial round-trip at 0, 2^63−1, 2^63, 2^64−1; out-of-range rejected; a serial ≥ 2^63 stored and matched in SQLite. **Real Windows:** 16-byte ID, method `file_id_info`; **cross-checked against Python's own `os.stat().st_ino`**; same identity across rename, move into an accented subfolder and an edit; different files with same content differ; hard link = same identity; copy and replace-save get new identities (why reconciliation M6.1 matters); missing file → None; directories work; fallback method agrees with FileIdInfo; **another process renamed and deleted the file while Magnet's handle was open**; 200 deletes by another process while identities were read in a loop → 0 errors. identity.py coverage 96%.
- Live check on the spec document: method `file_id_info`, identity read; **SHA-256 and modified time identical before and after** (path with an em dash worked).
- Gate status: n/a
- Known limits: replace-saves (Word) give the same path a new identity — handled by path continuity now and by reconciliation in M6.1. Identity is not yet called by the pipeline (M1.21).
- Next: M1.13 — metadata (size, timestamps, type by extension + signature).

### 2026-11-28 — M1.11 Stability check + dedup
- Built: `files/stability.py` — `StabilityGate` (after the download tracker):
  - **Stable** = size + mtime identical over 3 consecutive looks 1 s apart (released ~2 s after the last write); looks use `stat` only — never opens for writing, never locks. Looks rate-limited to the interval however often `tick()` runs.
  - **Merge**: events for a waiting path collapse into one, keeping the first arrival time and any `temp_path`; a change restarts the count.
  - **Duplicates (by content, not just time)**: a `modified` waits like anything else; at release, if size + mtime equal what was last released for that path, it is an echo and dropped. Repeated rename notifications within 2 s dropped.
  - **Replace-save**: deletes held 5 s; delete + re-create of a file that existed → one `modified` (Word/editor saves); a file created and deleted before it was ever stable → nothing (Office `~$` lock files).
  - **Downloads**: waits without looking while `is_pending()` (Firefox placeholder).
  - **Never stuck / never leaking**: still changing after 5 min → released anyway (`forced`); gone with no delete event after 5 min → dropped (`vanished`). Rename of a waiting file follows it.
  - Settings `stability_checks` (3), `stability_interval_s` (1.0), `dedup_window_s` (2.0).
- Bugs found and fixed during the task: (1) first draft's delete handling was muddled (an always-False helper) → rewritten as three explicit cases; (2) a missing file with no delete event would wait forever → dropped after max wait; (3) **found on a real disk**: the replace-save was recognised but then dropped as a "duplicate" because it came 1.99 s after the first release — a time-only rule can't tell an echo from a quick real edit, so duplicates are now decided by comparing file state.
- Files changed: backend/magnet/files/stability.py, backend/magnet/core/config.py, backend/tests/unit/test_stability.py, backend/tests/windows/test_stability_real.py, docs/*
- Tests run: `scripts\check.py` all ok — **309 passed** (28 new). Simulated (25) incl. growing file, fast ticks, merge, restart, max wait, stat errors, echo vs quick real edit, replace-save (known file and file from before Magnet started), delete hold, Office lock file, re-create, ghost file, Firefox placeholder held 30 s then released complete, rename while waiting, duplicate rename, burst, flush. **Real Windows (3): a writer holding the file with share mode 0 (no sharing at all) for 3 s — zero write errors, zero stat errors, released only after it closed**; full chain watcher → tracker → gate on a Firefox-style download → exactly one complete `manual.pdf`; Word-style replace-save → `created` then one `modified`, no `.tmp` surfaced. Real-disk suites 0 failures in 5 repeated runs. stability.py coverage 98%.
- Gate status: n/a
- Known limits: a file replaced with byte-identical size and mtime would count as an echo (practically impossible: a new file gets a new mtime). Full suite now ~87 s; a `slow` marker / `--fast` split may be worth adding.
- Next: M1.12 — file identity at first sight.

### 2026-11-28 — M1.10 Pending downloads
- Built:
  - `collectors/downloads.py` — `DownloadTracker.process()` rewrites the watcher stream: events on temp names (`.crdownload`, `.part`, `.tmp`, `.partial`, `.download`) are remembered, never passed on; temp → temp rename (Chromium's `Unconfirmed N.crdownload` → `name.pdf.crdownload`) keeps the same download; temp → final rename emits **one** `created` with the **download start time** and `temp_path`; temp deleted = cancelled; `expire()` drops temps idle ≥ 30 min (abandoned). Firefox's empty final-name placeholder: `is_pending()` is True for it and its events are swallowed while the `.part` is pending. A real file renamed *to* a temp name → `deleted`.
  - `FileObservation.temp_path` field.
  - `FileWatcher` now sets watchdog's batching timeout to 0.2 s (D16).
- Finding: watchdog's default 1 s batching delayed every arrival time by ~1 s (measured +1009 ms → +222 ms after the change). Found because a real-disk test checked the download start time against the wall clock. My first guess (tracker losing the `.part`) was wrong; the raw event dump showed the tracker was correct.
- Files changed: backend/magnet/collectors/downloads.py, file_watcher.py, backend/magnet/core/observations.py, backend/tests/unit/test_downloads.py, backend/tests/integration/test_downloads_disk.py, docs/*
- Tests run: `scripts\check.py` all ok — **281 passed** (26 new). Simulated (23): temp-name detection (incl. `party.pdf` is not temp), Firefox 5-minute download → final stamped at start, placeholder pending then released, Chromium rename chain, cancel, abandon after 30 min / slow download kept alive by activity, unknown temp completion, editor `.tmp` save, real file → temp name = delete, pass-through, bursts, two parallel downloads, processor → tracker chain. **Real disk (3):** Firefox-style (placeholder + `.part` + overwrite) → one `report.pdf` stamped ≈ start, no `.part` surfaced, content intact; Chromium-style chain → only `invoice.pdf`; cancelled → nothing. Integration suite 0 failures in 5 repeated runs. downloads.py coverage 99%.
- Gate status: n/a
- Known limits / handed on: the placeholder's first `created` still passes the tracker (it isn't known as a placeholder until the `.part` appears) — M1.11 must check `is_pending()` before accepting a file. Word-style replace-saves arrive as delete + create of the same path — M1.11 must merge them. `expire()` needs a periodic call (wired in M1.21). Whole suite now ~70 s; the real-disk tests are most of the growth.
- Next: M1.11 — stability check + dedup.

### 2026-11-28 — M1.9 Watcher events → observations
- Built:
  - New dependency **watchdog 7.1.1** (spec §12; ReadDirectoryChangesW on Windows), with reason in pyproject.
  - `core/observations.py` — `FileEventKind` (created, modified, deleted, moved, burst) and frozen `FileObservation` (arrival `ts`, kind, path, root, dest_path, count).
  - `collectors/file_watcher.py` — `FileEventProcessor` (pure, clock-driven): arrival time taken the instant an event is received; skips directory events, skip-list folders at any depth (case-insensitive; D1 list), `desktop.ini` / `Thumbs.db`, the root itself and paths outside roots; moves out of watched folders → `deleted`, moves in → `created`, moves into a skipped folder → `deleted`. **Burst batching (D1b):** events held 2 s per subtree (first folder under the root); > 50 in a window → held and further events dropped, and when quiet for a window **one** `burst` observation (true count, first event's time) + one rescan request. `flush_all()` on stop releases held events with original times. `FileWatcher`: watchdog `Observer` recursive over watch roots + 0.5 s flush thread; handler never lets an exception kill the observer thread.
- Design fix during the task: the first version emitted the burst observation at detection, reporting 51 instead of 500 events; it now emits at the end of the burst with the full count.
- Files changed: backend/pyproject.toml, backend/magnet/core/observations.py, backend/magnet/collectors/file_watcher.py, backend/tests/unit/test_file_watcher.py, backend/tests/integration/test_file_watcher_disk.py, docs/*
- Tests run: `scripts\check.py` all ok — **255 passed** (36 new). Simulated (fake clock, 30): each event type held then emitted with arrival time; rename; move between roots / out / in / into node_modules; order across subtrees; 11 skipped-path cases; directory events; look-alike names kept; Unicode; **500-file burst → exactly one `burst` (count 500, first event's time) and one rescan after it goes quiet**; burst in one subtree doesn't hide others; 50 = not a burst, 51 = burst; steady 10 events/s stream not a burst; root-level burst; `flush_all`; emit/rescan errors counted. **Real disk (6):** create → modify → rename → delete with arrival time ≤ 50 ms early bound; nested Unicode folder; move into a subfolder; node_modules / .git ignored; **real 500-file burst → one `burst` (≥ 500 events), no individual events leaked, one rescan**; stop releases held events. Disk tests stable: 0 failures in 5 repeated runs. file_watcher.py coverage 97%.
- Gate status: n/a
- Known limits: directory renames arrive as one directory event, which is skipped — files inside a renamed folder are followed by identity reconciliation (M6.1) / rescan (M1.14). Temp download names, stability and dedup are the next tasks (M1.10, M1.11). Not wired to storage yet (M1.21).
- Next: M1.10 — pending downloads (`.crdownload`, `.part`, …).

### 2026-11-28 — M1.8 Known folders
- Built:
  - `collectors/win32.py` — `Win32FolderApi.known_folder_path()` via `SHGetKnownFolderPath` (KF_FLAG_DONT_VERIFY so a not-yet-created Screenshots folder still resolves); the returned buffer is copied before `CoTaskMemFree` (caught and fixed a use-after-free in my first draft before it ran).
  - `collectors/known_folders.py` — `resolve_watched_folders()` (Desktop, Downloads, Pictures, Screenshots by FOLDERID + extra folders from settings; case-insensitive de-duplication; missing folders kept with `exists=False`), `watch_roots()` (existing folders minus those nested in another, so the recursive watcher never watches a tree twice), `folder_for()` (most specific folder, so Screenshots beats Pictures), `is_within()` (whole path components).
  - Settings `watched_known_folders` (default all four) and `extra_watched_folders`.
- Files changed: backend/magnet/collectors/win32.py, known_folders.py, backend/magnet/core/config.py, backend/tests/unit/test_known_folders.py, backend/tests/windows/test_window_hooks_real.py, docs/*
- Tests run: `scripts\check.py` all ok — **219 passed** (16 new). Simulated: all four resolved through the API (4 calls, nothing guessed); **OneDrive-redirected Desktop/Pictures followed**; Unicode path ("Élodie", "Bureau – Résistances"); missing folder reported but not watched; unresolvable folder skipped; extras + case-insensitive duplicate dropped; nested Screenshots excluded from watch roots; most-specific folder lookup; `is_within` edge cases (`DesktopOld` is not inside `Desktop`); settings validated. Real Windows: all four resolve, unknown FOLDERID → None. known_folders.py coverage 100%.
- Live result on this PC: desktop `C:\Users\PC\Desktop`, downloads `C:\Users\PC\Downloads`, pictures `C:\Users\PC\Pictures`, screenshots `C:\Users\PC\Pictures\Screenshots` — all exist, matching environment.md; watch roots = desktop, downloads, pictures.
- Gate status: n/a
- Known limits: if OneDrive redirects a folder *while Magnet runs*, the change is picked up at the next start (no live re-resolution yet).
- Next: M1.9 — recursive watcher events → observations.

### 2026-11-28 — M1.7 Idle detection
- Built:
  - `collectors/idle.py` — `IdleDetector.check()` (run every 5 s): emits only on change — `idle_start` / `idle_end` (no input for `idle_threshold_s`, default 300; timestamps back-dated to the last input), `lock` / `unlock`, `suspend` / `resume` (gap between checks ≥ max(6 × interval, 60 s); suspend stamped at the last check before the gap). Errors in the API or emit are counted, never raised.
  - `collectors/win32.py` — `Win32InputApi`: `idle_ms()` via GetLastInputInfo/GetTickCount (wrap-safe 32-bit maths), `is_locked()` via OpenInputDesktop. Read-only; no keyboard or mouse hooks.
  - Settings `idle_threshold_s` (300, 30–7200) and `idle_check_interval_s` (5).
  - Architecture D15: polling instead of session/power messages.
- Files changed: backend/magnet/collectors/idle.py, win32.py, backend/magnet/core/config.py, backend/tests/unit/test_idle.py, backend/tests/windows/test_window_hooks_real.py, docs/*
- Tests run: `scripts\check.py` all ok — **203 passed** (16 new). Fake clock + fake input: 17 minutes of typing → nothing; idle_start back-dated to last input; idle_end at the moment of input; 60 idle minutes → one event; exact threshold; lock/unlock without repeats; long lock → lock, idle_start, unlock, idle_end; overnight gap → suspend at last check + resume at wake; 50 s slow check is not sleep; first check never reports sleep; API and emit errors counted; settings validated; idle_start stored through the real sink with no title/process. Real Windows: idle time and lock state readable (live: 49.7 s idle, unlocked). idle.py coverage 100%.
- Gate status: n/a
- Known limits: lock/sleep accuracy is one check interval (5 s). Sleep detection relies on the wall clock; a manual clock change of more than 60 s would look like a sleep (rare).
- Next: M1.8 — known folders (SHGetKnownFolderPath).

### 2026-11-28 — M1.6 5-second safety poll
- Built:
  - `WindowCollector.poll()` — reads the foreground window and, only if the window or its title differs from the last recorded one, emits a `poll` observation; otherwise stores nothing. Health counters `polls`, `poll_catches`, `stale_skipped`.
  - Collector made race-safe: every entry point (hook foreground, hook name change, poll) decides and emits under one lock; identical consecutive observations are never emitted (a late hook event after the poll caught the switch is dropped).
  - **Bug found by the race test and fixed:** the poll read the foreground window *outside* the lock, so under contention it could record a window that was no longer in front, out of order (failed ~1 in 5 suite runs). Now read inside the lock, and a late foreground hook event for a window that is no longer in front is skipped as stale.
  - `collectors/periodic.py` — `PeriodicThread`: runs a task every N s, logs and counts errors and keeps going, `stop()` wakes it immediately. Reused later for idle, rescan and the engine tick.
  - Setting `window_poll_interval_s` (default 5, 1–60).
  - Shared test doubles moved to `tests/fakes.py`.
- Files changed: backend/magnet/collectors/window_collector.py, periodic.py, backend/magnet/core/config.py, backend/tests/fakes.py, backend/tests/unit/test_window_poll.py, test_window_collector.py, docs/*
- Tests run: `scripts\check.py` all ok, twice — **187 passed** (16 new): missed switch and missed title caught by poll; 100 unchanged polls store nothing; first poll records the starting window; late hook after poll not duplicated; stale hook skipped; API errors survived; **hook + poll threads racing over 400 switches never store a duplicate — 0 failures in 50 repeated runs after the fix**; periodic thread runs, survives errors, stops promptly; setting validated. Coverage window_collector 91%, periodic 98%.
- Gate status: n/a
- Known limits: the periodic-thread tests use short real sleeps (generous thresholds); watch for flakiness on slow CI machines.
- Next: M1.7 — idle detection.

### 2026-11-28 — M1.5 Window collector: WinEvent hooks
- Built:
  - `collectors/win32.py` — ctypes bindings (no pywin32 needed yet): SetWinEventHook/UnhookWinEvent, message loop calls, GetForegroundWindow, GetWindowText, GetWindowThreadProcessId, OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION) + QueryFullProcessImageName. `Win32WindowApi` (read-only). Windows-only import.
  - `collectors/window_collector.py` — `WindowCollector` (pure, thread-safe): foreground → `foreground` observation; name change → `title_change` only for the foreground window's own title (OBJID_WINDOW/CHILDID_SELF) and only when the text really changed; access denied → no process name ("unknown process"), not an error; lookup or emit failures counted in `health`, never raised into the hook thread. `WinEventHookThread`: dedicated thread, creates its message queue, installs both hooks (out-of-context, skip own process), GetMessage loop, stop via WM_QUIT, unhooks on exit.
- Files changed: backend/magnet/collectors/win32.py, window_collector.py, backend/tests/unit/test_window_collector.py, backend/tests/windows/test_window_hooks_real.py, docs/*
- Tests run: `scripts\check.py` all ok — **171 passed** (17 new: 12 simulated, 5 real Windows). Real: API describes this process; nonsense handles → None; foreground window describable; **hooks receive ≥ 10 real rename events from a hidden Tk window in a helper process** and stop cleanly; stop idempotent. CI variant `--no-windows`: 166 passed, 5 deselected. Coverage: window_collector 87%, win32 88%.
- Live check (20 s on the real desktop, titles not printed): initial foreground identified as firefox.exe with PID and a 59-char title; 0 raw events in the window, consistent with no window switching during the run.
- Gate status: n/a
- Known limits: event time uses Magnet's clock at callback time, not the event's tick count (latency is milliseconds). Real-desktop tests are skipped in GitHub CI (no guaranteed interactive desktop). Not yet wired into the engine or sink — that is M1.21.
- Next: M1.6 — 5-second safety poll.

### 2026-11-28 — M1.4 Pause / resume
- Built:
  - `privacy/pause.py` — `PauseControl` over `<data_dir>/pause.json` (D14): `pause(duration_ms=None)`, `resume()`, `status()` / `is_paused()`. Timed pauses expire by clock; indefinite ones wait for resume. Atomic writes (temp + replace). Missing file = not paused; unreadable/malformed file = **paused** (fail closed) and logged.
  - `collectors/context_sink.py` — pause gate before the privacy filter: while paused, `record()` drops the observation and returns None; `check_pause()` stores a bare `paused` / `unpaused` marker on each change (engine will call it on its tick).
  - CLI: `magnet pause`, `magnet pause --for 1h30m` (s/m/h/d, max 7 days; bad input = usage error), `magnet resume`. Never touches the database, so works while the engine holds the write lock.
- Files changed: backend/magnet/privacy/pause.py, backend/magnet/collectors/context_sink.py, backend/magnet/cli.py, backend/tests/unit/test_pause.py, backend/tests/unit/test_privacy.py, docs/*
- Tests run: `scripts\check.py` all ok — **154 passed** (32 new): default not paused; indefinite pause survives 30 days of fake clock; timed pause ends exactly at `until`; state shared across instances; re-pause replaces; 4 corrupt-file cases stay paused; no temp files left; **5 window observations while paused → only one bare `paused` row stored, no title**; FOREGROUND → PAUSED → UNPAUSED → FOREGROUND order after a timed pause; tick notices pause without activity and doesn't duplicate markers; duration parser (5 good, 7 bad); CLI pause/resume/timed; pause works while the DB lock is held. Coverage pause.py 94%, context_sink 100%. Manual smoke run of the real CLI OK.
- Gate status: n/a
- Known limits: files arriving during a pause are recorded later by the rescan (M1.14), per D14. Tray pause comes with M5.8.
- Next: M1.5 — window collector (WinEvent hooks).

### 2026-11-28 — M1.3 Exclusions + redaction
- Built:
  - `core/observations.py` — `ContextEvent` (moved here from models so collectors and attribution don't depend on the database) and frozen `WindowObservation` with `stripped()`.
  - `privacy/exclusions.py` — pure `ExclusionSet.from_rules()`: process (case-insensitive name, falls back to the exe path's file name), title regex (case-insensitive search; **an invalid regex fails closed** and is matched as literal text), folder prefix (whole path components, `/` or `\`, case-insensitive, Unicode), extension (with or without dot).
  - `privacy/redaction.py` — `PrivacyFilter.apply()`: excluded app *or* sensitive title → only ts, event and idle survive, `excluded=True` (no process name, path, PID, handle or title). `update()` swaps rules at runtime; `path_allowed()` for the file watcher.
  - `collectors/context_sink.py` — `ContextSink.record()`: the only route from a collector to the write queue, always through the filter.
  - `database/repositories/exclusions.py` — loads enabled rules from `excluded_patterns`.
  - Test speed: session-scoped migrated template DB + `migrated_db` / `engine` fixtures in conftest (copy instead of migrate per test).
  - `scripts/check.py` coverage guard now also covers `privacy/`.
- Files changed: backend/magnet/core/observations.py, backend/magnet/privacy/{exclusions,redaction}.py, backend/magnet/collectors/context_sink.py, backend/magnet/database/repositories/exclusions.py, backend/magnet/database/models.py, backend/scripts/check.py, backend/tests/conftest.py, backend/tests/unit/test_privacy.py (+ two test files switched to shared fixtures), docs/*
- Tests run: `scripts\check.py` all ok — **122 passed** (25 new). End to end with the shipped defaults through a real WriteQueue: 4 secret titles (Google sign-in, bank login, Firefox Private Browsing, verification code) → the whole `context_log` row dump contains neither the title **nor "firefox"**; KeePassXC stored as a bare excluded marker; a normal VS Code window stored in full; a user-added WhatsApp rule applies; disabled rules ignored. Coverage: exclusions 100%, redaction 95%, context_sink 100%.
- Gate status: n/a
- Known limits: rules are loaded once and swapped with `update()`; nothing triggers a reload yet (comes with the Settings page / CLI). `database/repositories` imports `privacy` types — a small coupling, acceptable. Suite ~42 s; remaining time is mostly tests that exercise migrations themselves.
- Next: M1.4 — pause / resume.

### 2026-11-28 — M1.2 Write queue + magnet.lock
- Built:
  - `database/write_queue.py` — `WriteQueue`: one writer thread; `submit(command) -> Future` (thread-safe, carries the caller's context vars such as the correlation ID), `call()` to wait. Commands run in submission order; up to `batch_size` (200) per transaction, each in its own SAVEPOINT so a failing command rolls back alone. Futures resolve only after commit. Bounded queue (10,000) with a 5 s submit timeout → `WriteQueueFullError`. `stop()` drains everything queued, then joins; submitting after stop → `WriterStoppedError`. Stats: committed, failed, batches, last_error.
  - `database/lock.py` — `WriteLock` on `<data_dir>/magnet.lock`: OS byte-range lock (msvcrt on Windows), so the OS frees it if the holder crashes — no stale-lock problem. Holder PID written for diagnostics; `LockHeldError` names it.
  - `magnet db upgrade` now takes the lock; refused with a clear message while another process (the future engine) holds it.
- Files changed: backend/magnet/database/write_queue.py, lock.py, backend/magnet/cli.py, backend/tests/unit/test_write_queue.py, test_lock.py, backend/pyproject.toml (S603 allowed in tests), docs/*
- Tests run: `scripts\check.py` all ok — **97 passed** (20 new). Write queue: result visible from another connection once returned; commands only on the writer thread; 8 threads × 250 items all stored in per-producer order with batching; failing command and UNIQUE violation isolated; stop drains 2,000 queued items; submit before start / after stop refused; correlation ID reaches the writer; cancelled command never runs. Lock: acquire/release/reuse; second holder refused (same process and another process); **lock freed after the holder process is hard-killed**; CLI upgrade refused while held and writes nothing. Coverage: write_queue 89%, lock 95%, guarded 93%.
- Gate status: n/a
- Known limits / findings:
  - On Windows the venv `python.exe` is a launcher that starts the real interpreter as a child, so `Popen.pid` ≠ the real process. Matters for the crash-restart watchdog (M6.6): it must track the real engine PID (e.g. from `magnet.lock`), not the launcher's.
  - Writer-thread crash path (`_fail_remaining`) is defensive and not covered by tests.
  - Test suite now ~60 s (each test migrates a fresh DB). Worth a shared migrated template DB soon.
- Next: M1.3 — exclusions + redaction before enqueue.

### 2026-11-28 — M1.1 Observation tables migration
- Built:
  - Models: `ContextLogRow`, `FileRow`, `FileEventRow`, `FileOriginRow`, `ExcludedPatternRow`, with string enums stored as values + CHECK constraints (`ContextEvent`, `FileStatus`, `HashKind`, `FileEventType`, `FileEventSource`, `OriginSource`, `ExclusionKind`). Naming convention now covers multi-column constraints.
  - Migration `0002_observation_tables` — autogenerated from the models (so they match by construction), then reviewed; seeds 17 default exclusions (password managers, Windows credential/consent/lock screens, InPrivate / Firefox Private Browsing / Incognito, sensitive title words). The list is frozen in the migration; later migrations add to it.
  - Schema deviations from spec §9 recorded in architecture.md §5 (event column, public_id, arrived_while_not_running, nullable identity, zone_id, RESTRICT FKs, word-boundary patterns).
  - Tests that hardcoded revision "0001" now use the head revision.
- Files changed: backend/magnet/database/models.py, backend/magnet/database/migrations/versions/0002_observation_tables.py, backend/pyproject.toml (migrations no longer excluded from ruff), backend/tests/unit/test_schema_observations.py, test_database.py, test_cli.py, docs/*
- Tests run: `scripts\check.py` all ok — **77 passed** (29 new): tables/columns (no project_id in context_log), spec indexes, downgrade to 0001 and back, default exclusions present + enabled, 15 title cases (e.g. "Login | My Bank" excluded; "Banner design.psd", "Design inspiration", "Dialog interface", "LoginController.java" not), regexes compile, unique constraints (kind+pattern, volume+file ID, one origin per source), files without identity allowed, FK required, files with history cannot be deleted, bad enum rejected by ORM **and** by the DB CHECK. Coverage guarded 95%, total 96%. Real data dir untouched.
- Gate status: n/a
- Known limits: `password` title pattern is deliberately broad (e.g. a `PasswordReset.java` editor window is excluded) — safer side; user can disable it. Test suite now ~29 s because each test migrates a fresh DB; can share a migrated template DB later if it grows.
- Next: M1.2 — single-writer queue + `magnet.lock`.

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
