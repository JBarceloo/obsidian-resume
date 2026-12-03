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
| T1 | S1 | inline | done | (this commit) |
| T2 | S2 | inline (Risk item 1: moves existing notes) | pending | — (vault only) |

## Log

- **L1 (2026-12-03, user, verbatim):** "En Knowledge habria que separar los articulos que estan clasificados por categorias de los conceptos por ejemplo Agentes de Ia(Knowledge/Agentes de IA/Agentes de IA) no deberia estar en ek mismo sitio que Ancho de banda cognitivo"
- **L2 (user choice):** "Carpeta Topics aparte"
