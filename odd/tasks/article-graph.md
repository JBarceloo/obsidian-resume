# Article graph, writing tier and "Por tipo" view

Objective: link articles through topic hubs and concepts, let the agent pick Sonnet 5.5 or Opus 5.5 by complexity, and add the "Por tipo" Base view.
Branch: `feat/video-knowledge-mcp`. Delivery: `ask-on-risk`. Test runner: `uv run pytest`.

## Specs

- **S1** — "Add the "Por tipo"": the real vault Base `05 - Dashboards/Video Library.base` gets a "Por tipo" view grouped by `article_type`. A backup is kept outside the vault, and Obsidian's formatting of the other views is preserved.
- **S2** — "the agent should decide if using sonnet 5.5 or opus 5.5 depending on the complexity".
  - The server stays provider-independent. With a ready transcript, `get_job_status` returns a `writing_profile`: metrics plus `recommended_tier` (`standard` | `deep`) and the reasons for it.
  - The skill maps `standard` → Sonnet 5.5 and `deep` → Opus 5.5 and delegates the writing to a subagent with that model in Claude Code.
  - Clients that cannot pick a model per subtask write the article themselves.
  - `draft_model` records the model that actually wrote the article.
- **S3** — "implement a graph in order to hace relation between articles think this very carefully maybe sections like AI inside articles then articles that has smth in common link with other one, etc".
  - Topic hubs (sections such as AI) are folder notes in `02 - Knowledge/<Topic>/<Topic>.md`, `type: topic`. A hub embeds Bases that list its articles and concepts; these are dynamic, so the server never edits a hub after creating it.
  - The `topics` property of articles and concepts holds wikilinks to hubs, which creates graph edges.
  - Topic names are resolved against existing hubs by name or alias:
    - an existing hub is reused;
    - a missing hub is created automatically (new file only);
    - when a similar hub exists, or a non-topic note has the same name, no hub is created, the topic stays plain text and a warning is returned.
  - A concept note gets the topic of its folder, except the default folder ("General").
  - `find_related_notes` returns `existing_topics`, so the agent reuses them. It also ranks articles that share topics or concepts, with a reason.
  - Articles connect to each other through shared concept and hub nodes. A direct article-to-article link is created only for a typed, justified relation: a shared topic or keyword is not a relation (user rule from L1).
- **S4** — The existing notes are migrated through a `link-topics` CLI command (with `--dry-run`).
  - It rewrites only the `topics` property of server-generated articles and concepts, as a minimal, hash-guarded frontmatter edit.
  - It keeps the recorded article hash in sync and creates the missing hubs.

## Tasks

| ID | Specs | Route | Status | Commit |
|----|-------|-------|--------|--------|
| T1 | S1 | inline | done | — (vault only; backup `~/.local/share/video-knowledge-mcp/backups/Video Library.base.bak-20261203`) |
| T2 | S2 | inline | done | e50459b |
| T3 | S3 | inline | done | ce7286a, 1a03697 |
| T4 | S4 | inline + independent verifier (Risk item 1: edits existing notes) | done | 6d7d830, 1a03697 |

Route evidence: one sequential feature, no parallel units, so no writer trigger.

## Log

- **L1 (2026-12-03, user, verbatim):** "Let implement the following: Add the "Por tipo", the agent should decide if using sonnet 5.5 or opus 5.5 depending on the complexity, implement a graph in order to hace relation between articles think this very carefully maybe sections like AI inside articles then articles that has smth in common link with other one, etc"
- **L2 (design):**
  - Bases have no API for the server to edit a hub's list, so hubs embed inline `base` blocks with `this.file` filters (obsidian-bases skill: when embedded, `this` refers to the embedding note).
  - Folder notes match SPEC §"Estructura propuesta", where topic folders such as `02 - Knowledge/AI/` are the sections.
  - The writing tier is provider-neutral because the server must not know client model names.
- **L3 (evidence):**
  - T1: "Por tipo" view inserted before "Por tema" in the real Base. Only those 9 lines differ from the backup, and the YAML parses with 9 views.
  - T2: `writing.py` sets `deep` at 30,000+ characters, 45+ min or 2+ labelled speakers. The job result now records `speakers`. The skill maps `standard` → Sonnet 5.5 and `deep` → Opus 5.5 and delegates steps 4–9 to an Agent subagent. Tests: 4 unit tests plus a get_job_status check.
  - T3: `TopicService` creates hubs as folder notes with two inline Bases (`file.hasLink(this.file)`). Articles and concepts link hubs from `topics`. The existing hub is reused by name or alias; a similar hub or a non-topic note blocks creation, with a warning. `find_related_notes` adds `existing_topics` and a "same topic" reason. Hubs are excluded from related candidates but still count as duplicates. Tests: 8 integration tests.
  - T4: `link-topics [--dry-run]`, using `frontmatter.set_list` (a minimal edit validated by re-parsing) and the hash guard, notifying the article-hash listener.
  - Independent verifier (sonnet), with probes on a scratch copy of the real vault: S2 PASS, S3 PARTIAL, S4 PARTIAL.
    - B1: `set_list` left continuation lines of multi-line values, producing invalid YAML.
    - B2: a topic like "Foo: Bar" collided by sanitized file name with an existing "Foo Bar" note.
  - One correction batch (1a03697) fixed both, with regression tests. Recheck: the verifier's 21 set_list probes now produce valid YAML with only `topics` changed, or refuse (None).
  - 204 tests pass; ruff is clean.
  - Real vault:
    - Backup: `~/.local/share/video-knowledge-mcp/backups/vault-before-link-topics-20261203.tar.gz`.
    - `link-topics` changed 8 notes (only `topics` lines, by diff against the backup) and created the hubs Agentes de IA, Desarrollo de software and Herramientas. A second dry run reports 0.
  - Not verified:
    - Base rendering in the Obsidian UI: Obsidian was not running.
    - Live Sonnet/Opus delegation: needs a new video.
- **L4 (2026-12-03, live evidence):**
  - The T3 Code video (job c07e5df438cd) was written with `draft_model: claude-sonnet-5-5` (standard tier).
  - The user confirmed that the hub Bases render in Obsidian and that a long video was routed to Opus.
