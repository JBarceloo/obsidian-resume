# Vault synthesis: ask questions across the vault and save synthesis notes

Objective: read side of the knowledge base. The agent answers questions from the existing notes (with citations) and can save a synthesis note that combines several notes on one topic.
Branch: `feat/vault-synthesis`. Delivery: `ask-on-risk`. Test runner: `uv run pytest` (lint: `uv run ruff check src tests`).

## Specs

- **S1** — "Create the implementation for the next feature". The next feature is item 1 of the list given on 2026-12-10: "\"Ask my vault\" and synthesis notes. Right now the vault only grows. This would let you ask questions across your notes, or have me write a note that combines several articles on one topic."
- **S2** — Design (parent decision): tool `list_topic_notes(topic)`. It resolves a topic by hub name, alias or link and returns the hub path plus every note whose `topics` property links that hub: path, title, type, summary (the `summary` property, or the first prose paragraph of the body, at most 300 characters) and date. An unknown topic is a `note_not_found` error listing the existing topics.
- **S3** — Design (parent decision): tool `save_synthesis_note(title, content, source_paths, topics, draft_model, question=None, update_existing=False)`.
  - Writes `Syntheses/<title>.md` (`[vault] syntheses_dir`), `type: synthesis`, with `question`, `topics` (hub links, missing hubs created like for articles), `sources` (links), `source_count`, `draft_model`, `created_at`, `updated_at` and tag `knowledge/synthesis`. Body: H1, the content, `## Fuentes` with one link per source.
  - At least 2 sources; every source must be an existing note and not a transcript or page source (`video-transcript`, `web-source`). Content without frontmatter, at least 300 characters; a leading H1 and a `Fuentes` section in the content are dropped.
  - Wikilinks in the content that are not sources come back as warnings ("not a source", or "does not exist"); topic hubs are not reported. The note is still saved.
  - An existing synthesis with the same name is a `duplicate_detected` error unless `update_existing=true`, which replaces it (hash-guarded) and keeps `created_at`. A non-synthesis note at that path is never replaced.
- **S4** — Skill `skills/vault-knowledge/SKILL.md` (Spanish triggers such as "qué dice mi vault sobre…", "haz una síntesis de…"): answer only from vault notes, cite them as wikilinks, say what the vault does not cover, never fill gaps from memory or the web; synthesis flow gathers at least 2 notes, writes in Spanish (agreements, disagreements, open questions) and saves with `save_synthesis_note`.
- **S5** — Docs: README, server instructions, config example; `init` creates the syntheses folder.

## Tasks

| ID | Specs | Route | Status | Commit |
|----|-------|-------|--------|--------|
| T1 | S2, S3 | inline (no writer reason: one unit; Risk: none, new notes only) | done | bf06346 |
| T2 | S4, S5 | inline (passive docs plus agent-facing instructions) | done | docs(vault) skill commit |

## Log

- **L1 (2026-12-10, user, verbatim):** "Create the implementation for the next feature"
- **L2 (design):** reuses `VaultIndex`, `TopicService.resolve` and the hash-guarded `replace_note`. Topic hubs get no "Síntesis" section in this feature: syntheses still link their hubs through `topics`, so they appear in the hub's backlinks and in the graph. Listing them inside hubs (with an `upgrade-bases` step for existing hubs) is a follow-up.
- **L3 (evidence, T1):** `knowledge/synthesis.py` (`SynthesisService`), `tools/synthesis_tools.py` (`list_topic_notes`, `save_synthesis_note`), `[vault] syntheses_dir`, `init` creates the folder. Error codes follow the existing ones: an unknown topic is `note_not_found`, invalid sources or content `validation_error`. RED observed for 6 integration tests in tests/integration/test_synthesis.py, then GREEN. `uv run pytest`: 365 passed; ruff clean.
- **L4 (evidence, T2 + live check):** skill `skills/vault-knowledge/SKILL.md` (linked into `~/.agents/skills`, `~/.claude/skills` and `~/.gemini/skills`), README "Ask your vault" section, tools table, notes table, limitation, server instructions, config example. Read-only live run on the real vault: `Finanzas personales` lists 4 notes, `Agentes de IA` 21, an unknown topic lists the 4 existing ones. `uv run pytest`: 365 passed; ruff clean. Risk: none (new tools and new notes only; settings and `init` changes are additive).
- **L5 (2026-12-10, user, verbatim):** "Run the implementation in a new session". First live run: a synthesis of `Agentes de IA` from 12 notes, saved as `Syntheses/Trabajar con agentes de programación orquestación, revisión y verificación.md` (claude-opus-5-5). The writer reported that every concept note had an empty summary in `list_topic_notes`, and that `save_synthesis_note` silently accepted a link to a note that was not a source.
- **L6 (2026-12-10, user, verbatim, on fixing those two):** "si". S2 and S3 updated: concept notes get their first prose paragraph as summary, and links in the text that are not sources come back as warnings. RED observed for 2 new tests, then GREEN; the old test expecting an empty concept summary was updated to the new rule. Live: the 16 concepts of `Agentes de IA` now show summaries. `uv run pytest`: 367 passed; ruff clean.
