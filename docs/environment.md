# Magnet — Environment (M0.1)

Recorded 2026-11-28. Answers to spec §19 step 1 and the open questions in spec §21.
"Detected" = checked on the machine; "User" = answered by the user.

## Machine

| Item | Value | Source |
|---|---|---|
| OS | Windows 11 Home, version 10.0.26300 (build 26300) | Detected |
| Admin rights | User is in the Administrators group, but runs non-elevated (UAC). Elevation is possible when asked. | Detected |
| Python | Only 3.15.2 installed (`py` launcher present). **Decision: install Python 3.12 alongside it** for Magnet (done in M0.4). | Detected + User |
| Git | 2.56.1, on PATH | Detected |
| Smart App Control | **On.** Blocks unsigned executables, incl. pip's `.venv\Scripts\*.exe` launchers. Found in M0.4/M0.7. | Detected |

**Impact:** the normal path must still work without elevation (spec §5.4, §12). The optional USN journal (M6.4) is possible since the user can elevate.

## Folders

| Known folder | Path | OneDrive-redirected? |
|---|---|---|
| Desktop | `C:\Users\PC\Desktop` | No |
| Downloads | `C:\Users\PC\Downloads` | No |
| Pictures | `C:\Users\PC\Pictures` | No |
| Screenshots | `C:\Users\PC\Pictures\Screenshots` | No |
| Documents | `C:\Users\PC\Documents` | No |

OneDrive is installed (`C:\Users\PC\OneDrive`) but does not redirect these folders today. Known-folder resolution (M1.8) still uses SHGetKnownFolderPath so a later redirection keeps working; the OneDrive-redirection test uses a simulated path.

**Watched folders (V1 default):** Desktop, Downloads, Pictures, Screenshots — the spec defaults. No extra folders.

## Projects (User + Detected)

**Project root:** `C:\Users\PC\Desktop` (projects sit directly on the Desktop).

Folders found there (scan depth 1):

| Folder | Markers |
|---|---|
| `cv portfolio mohamed bouamlat` | package.json |
| `project` | .git, package.json |
| `Technique Résistances Maroc` | .git, package.json |
| `magnet` | none yet (this repo) |

**Impact:**
- The Desktop is both a project root **and** a watched folder. A file saved inside a project folder on the Desktop gets family-O "inside project path" (1.0); a loose file on the Desktop does not. Discovery must not treat the Desktop itself as one project.
- A folder name contains a non-ASCII character (`é`): paths must be handled as Unicode throughout (test fixture needed in M1.9 / M3.2).
- Projects with no folder: none named yet.

## Browsers

| Browser | Installed | Use |
|---|---|---|
| Firefox | Yes | **Main browser for downloads** (User) |
| Edge | Yes (installed with Windows) | **Not used** — user, 2026-11-28: "I use only Firefox" |
| Chrome | No | — |

**Decision (User): check, then decide.** In M1.16 we test what Firefox actually writes to the Zone.Identifier stream. If HostUrl/ReferrerUrl are missing, an opt-in, read-only Firefox download-history reader (copy of `places.sqlite`) is added to V1 as a new roadmap task. ~~The Edge history reader (M1.20) stays opt-in and lower priority.~~ **Dropped: the user uses only Firefox** (M1.20 removed from V1). Outcome of M1.16: Firefox reader (M1.20b) deferred until the 7-day run measures how many downloads lack a URL.

Default exclusions should also cover Firefox private windows ("Private Browsing" in the title), not only Edge InPrivate.

## Apps used daily (User + Detected)

- VS Code — `window.title` is **not customized** (default format), so workspace names appear in titles. ✅
- Windows Terminal
- JetBrains IDEs
- No design or office tools reported.

**Impact:** test VS Code and JetBrains title formats early (M3.6). Design-tool handling (Photoshop, etc.) and Recent-items resolution stay in scope but are lower priority.

## Privacy

- Exclusions: **spec defaults only** (password managers, private windows, login/bank/OTP title patterns, Windows security prompts). No extra apps.
- Raw window-title retention: **30 days** (default accepted).

## Open questions from spec §21 — resolved

| Question | Answer |
|---|---|
| Browser history opt-in acceptable, or Zone.Identifier only? | Check Firefox's Zone.Identifier first (M1.16); add opt-in Firefox history reader if URLs are missing. |
| French query words in V1? | No — English in V1, French in V2. |
| 30 days retention for raw titles? | Yes. |
| Which design tools daily? | None. IDEs: VS Code, JetBrains. |
| Code signing for V1? | No — **but see architecture.md D13**: Smart App Control blocks unsigned `.exe` files on this PC, so the release plan avoids shipping one. May be revisited in M6.8. |
