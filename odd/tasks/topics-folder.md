# Topics folder: topic hubs apart from concepts

Objective: store topic hubs in a top-level `Topics` folder instead of inside the concept folders of `Knowledge`, and migrate the real vault.
Branch: `feat/video-knowledge-mcp`. Delivery: `ask-on-risk`. Test runner: `uv run pytest`.

## Specs

- **S1** — "En Knowledge habria que separar los articulos que estan clasificados por categorias de los conceptos por ejemplo Agentes de Ia(Knowledge/Agentes de IA/Agentes de IA) no deberia estar en ek mismo sitio que Ancho de banda cognitivo".
  - User choice: "Carpeta Topics aparte". This is a `Topics` folder at the same level as `Articles`, and `Knowledge` holds only concepts.
  - New hubs are created at `Topics/<Topic>.md` (new setting `topics_dir`, default `Topics`).
  - Concepts stay in `Knowledge/<Topic>/<Concept>.md` and still link the hub named after their folder.
- **S2** — The real vault is migrated:
  - the existing hubs move to `Topics/`;
  - topic folders left empty are removed;
  - links resolve by note name, so their text does not change.
  - A backup is taken first, and every wikilink must resolve afterwards.

## Tasks

| ID | Specs | Route | Status | Commit |
|----|-------|-------|--------|--------|
| T1 | S1 | inline | done | 5c7a17e |
| T2 | S2 | inline + independent verifier (Risk item 1: moves existing notes) | done | — (vault only) |

## Log

- **L1 (2026-12-03, user, verbatim):** "En Knowledge habria que separar los articulos que estan clasificados por categorias de los conceptos por ejemplo Agentes de Ia(Knowledge/Agentes de IA/Agentes de IA) no deberia estar en ek mismo sitio que Ancho de banda cognitivo"
- **L2 (user choice):** "Carpeta Topics aparte"
- **L3 (evidence):**
  - T1: new setting `topics_dir` (default `Topics`). Hubs are created at `Topics/<Topic>.md`, `init-vault` creates the folder, and concepts still link the hub named after their folder. 206 tests pass; ruff is clean.
  - T2: backup `~/.local/share/video-knowledge-mcp/backups/vault-before-topics-folder-20261203.tar.gz`. The 3 hubs moved with unchanged bytes, and `Knowledge/Desarrollo de software` and `Knowledge/Herramientas` were removed once empty. All 23 notes' links resolve. Live resolution through the server returns the moved hubs.
  - Independent verifier (sonnet): S1 PASS, S2 PASS. Compared with the backup, the only difference is the 3 moves. A probe on a copy created `Topics/Nuevo Tema.md`, and `Topics` is not listed as a concept folder.
  - Known limit: setting `topics_dir` inside `knowledge_dir` would make `Topics` look like a concept folder. The default layout is unaffected.
