# Windows support: one codebase for Linux and Windows

Objective: make the server run natively on Windows without a separate version. Only the platform-specific spots branch on the OS, and Linux behaviour is unchanged.
Branch: `feat/windows-support`. Delivery: `ask-on-risk`. Test runner: `uv run pytest`.

## Specs

- **S1** — "How can I adapt the project for a friend that uses WIndows" / "Yes, are you doing something separate or adapting it so the code it is the same for both". Answer given: the same code for both. One `compat.IS_WINDOWS` flag selects the platform-specific behaviour.
- **S2** — The vault write lock works on Windows: `msvcrt.locking` on Windows, `fcntl.flock` elsewhere. The module imports on both systems.
- **S3** — Child processes (yt-dlp, ffmpeg, whisper.cpp) are stopped on timeout or cancel.
  - On Windows: kill the whole tree (`taskkill /T /F`, falling back to `kill()`), started without a console window.
  - Elsewhere: a new session plus `killpg`, as today.
- **S4** — Configured binaries resolve on Windows: paths with `/` or `\`, `~` and executables without `.exe` (PATHEXT).
- **S5** — On Windows the default folders are `%APPDATA%\video-knowledge-mcp` (config and `.env`) and `%LOCALAPPDATA%\video-knowledge-mcp\{data,cache}`. XDG variables still override them, and Linux keeps its current XDG defaults.
- **S6** — `doctor` does not report the `.env` as readable by others on Windows, where POSIX permissions do not apply. Error messages name the real config folder.
- **S7** — Logging to stderr never fails on a non-UTF-8 console.
- **S8** — The README has a Windows setup section.

## Tasks

| ID | Specs | Route | Status | Commit |
|----|-------|-------|--------|--------|
| T1 | S1-S7 | inline (Risk item 4: write lock; item 6: Windows branches cannot run in this environment) | done | 6468ec1 |
| T2 | S8 | inline | done | 930d270 + README fixes |

## Log

- **L1 (2026-12-05, user, verbatim):** "How can I adapt the project for a friend that uses WIndows"
- **L2 (2026-12-05, user, verbatim):** "Yes, are you doing something separate or adapting it so the code it is the same for both"
- **L3 (evidence):**
  - T1: `compat.IS_WINDOWS` selects the Windows or POSIX behaviour when the code runs.
    - Lock: `MsvcrtLock` on Windows, `FcntlLock` elsewhere.
    - Child processes on Windows: started with `CREATE_NO_WINDOW` and stopped with `taskkill /T /F` (absolute path), falling back to `kill()`.
    - `which()` sends Windows paths to `shutil.which`, which applies PATHEXT.
    - Default folders on Windows: `%APPDATA%` and `%LOCALAPPDATA%`.
    - `doctor` skips the POSIX permission check on Windows, and the logs escape characters the console cannot encode.
    - 16 new tests: the Windows branches use fakes and the flag; the POSIX ones run for real. 223 tests pass; ruff is clean.
  - Independent verifier (sonnet): S1–S7 PASS (the Windows behaviour is inferred from the CPython and Win32 APIs, not run), S8 PARTIAL. Its two README findings are fixed:
    - one `winget install` per package;
    - create `.claude\skills` before copying the skill.
  - Known limits:
    - Not run on Windows yet: needs a real `doctor` run and one video.
    - `_kill` blocks the event loop for up to 10 s while taskkill runs (timeout or cancel only).
    - On Python 3.12.0, `shutil.which` ignores PATHEXT for a full path without an extension; uv installs a newer Python by default.
    - Replacing a note marked read-only fails on Windows.
