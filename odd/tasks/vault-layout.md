# Vault layout: undated names, unnumbered folders, top-level Articles

Objective: name articles by title only, drop folder numbers and store articles in a top-level `Articles` folder, migrating the real vault.
Branch: `feat/video-knowledge-mcp`. Delivery: `ask-on-risk`. Test runner: `uv run pytest`.

## Specs

- **S1** — "Change the titles of the article to keep only the title and not the date".
  - New article files are `<Title>.md` and transcripts `<Title> - Transcript.md`, with no `YYYY-MM-DD - ` prefix.
  - Assumption: transcripts follow the article name.
  - A title that collides with an existing note name keeps the existing ` - <video id>` suffix.
- **S2** — "Remove the numbers of the folders only text".
  - Default folders: `Sources/Transcripts`, `Knowledge`, `Dashboards`.
- **S3** — "Create a neww folder called "Articles" and store there all the articles".
  - Default `articles_dir = "Articles"` (top level).
- **S4** — The real vault is migrated:
  - folders renamed;
  - article and transcript files renamed;
  - every wikilink to a renamed note rewritten in every note;
  - the state DB job paths and article hashes updated.
  - A backup is taken first, and all wikilinks must resolve afterwards.

## Tasks

| ID | Specs | Route | Status | Commit |
|----|-------|-------|--------|--------|
| T1 | S1-S3 | inline | done | 382660e |
| T2 | S4 | inline + independent verifier (Risk item 1: renames and rewrites existing notes) | done | — (vault and state DB, one-off script) |

## Log

- **L1 (2026-12-03, user, verbatim):** "Change the titles of the article to keep only the title and not the date. Remove the numbers of the folders only text. Create a neww folder called "Articles" and store there all the articles"
- **L2 (evidence):**
  - T1: new notes are named `<Title>.md` / `<Title> - Transcript.md`; default folders `Articles`, `Sources/Transcripts`, `Knowledge`, `Dashboards`. 205 tests pass.
  - T2: a one-off script (kept outside the repo) moved the folders, stripped the date prefixes, rewrote wikilinks and updated the state DB (job paths, article hashes, proposal paths).
  - Independent verifier (sonnet) on a scratch copy: S1 and S2 PASS, S3 and S4 PARTIAL with one blocker: proposal `changes` paths with accented characters were not rewritten (`json.dumps` escaped them), nor `dedupe_target` stems.
  - One correction: proposals are now rewritten field by field on the parsed JSON (`ensure_ascii=False`). Recheck on a fresh scratch copy: no stale proposal paths.
  - Real vault: backups `~/.local/share/video-knowledge-mcp/backups/vault-before-relayout-20261203.tar.gz` and `state-before-relayout-20261203.db`. After the migration: 19 notes, no unresolved links, no dated names, no numbered folders, no old path text; every job file exists.
  - Pre-existing, not caused by the migration: jobs de78b3f9c9b6 and b89d27fdd86d already had a recorded article hash that did not match the file, so `update_existing` on them creates a "(rev N)" note.
