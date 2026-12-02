# Video Knowledge MCP

Objective: local MCP server (`video-knowledge`) that turns YouTube/X URLs pasted in Claude Code or Antigravity into Spanish articles in Obsidian, linked into a knowledge graph. Reference: `SPEC.md`.
Branch: `feat/video-knowledge-mcp` · Delivery: `ask-on-risk` · Test runner: `uv run pytest` (pytest + pytest-asyncio), lint `uv run ruff check`.

## Specs

- **S1 — Implement the whole spec.** "Quiero que implementes íntegramente el sistema descrito en el documento `obsidian-video-knowledge-system-agent-spec.md`." (the attached file is `SPEC.md`). Phases in spec order (§19). "No te limites a generar archivos de ejemplo o pseudocódigo. Quiero una implementación real."
- **S2 — End-to-end user flow.** "1. Pego una URL directamente en el chat del agente. 2. El agente llama a la herramienta MCP correspondiente. 3. El sistema obtiene y procesa el contenido. 4. Se genera un artículo completo en castellano. 5. Se buscan documentos relacionados. 6. Se crean las relaciones y enlaces necesarios. 7. Se guarda todo en Obsidian. 8. El agente me devuelve únicamente el resultado y la ruta de los documentos creados." "No quiero extensiones de navegador, carpetas Inbox ni procesos manuales para capturar vídeos."
- **S3 — Provider independence.** "Implementa una interfaz común para los proveedores de transcripción y procesamiento. Investiga qué capacidades reales ofrece cada API." "No confundas Claude Code o Antigravity con un proveedor de transcripción" "No simules capacidades que un proveedor no tenga. Cuando una integración no esté disponible, utiliza un adaptador alternativo."
- **S4 — Knowledge graph (priority).** "Encontrar documentos relacionados semánticamente." "Identificar conceptos ya existentes." "Detectar conceptos nuevos que merezcan una nota propia." "Crear enlaces `[[wikilinks]]` entre documentos." "Identificar relaciones como `extends`, `supports`, `contradicts`, `explains` y `related_to`." "Detectar posibles duplicados." "Actualizar las relaciones existentes sin destruir información." "Mantener la procedencia de las afirmaciones y referencias a sus fuentes." "No quiero enlaces arbitrarios por compartir palabras clave. Las relaciones deben tener una justificación semántica."
- **S5 — Safe edits.** "No sobrescribas notas existentes sin comprobar su contenido. No modifiques documentos relacionados automáticamente cuando no tengas suficiente confianza en la relación: registra la propuesta para revisión."
- **S6 — Voxtype.** "Voxtype debe seguir siendo independiente y utilizarse exclusivamente para dictado de voz al agente."
- **S7 — Engineering qualities.** "Arquitectura modular." "Código limpio y tipado." "Interfaces bien definidas." "Configuración mediante variables de entorno y archivos de configuración." "Gestión correcta de errores y reintentos." "Logs útiles sin información sensible." "Seguridad en el acceso a la bóveda y en la descarga de URLs." "Pruebas automatizadas." "Documentación de instalación para Arch Linux / Omarchy." "No introduzcas dependencias innecesarias ni construyas funcionalidades que no aporten valor al objetivo."
- **S8 — Client integration.** "Configura la integración MCP para que pueda utilizarse desde Claude Code y Antigravity."
- **S9 — Verification per phase.** "Ejecuta las pruebas correspondientes." "Comprueba que las herramientas MCP funcionan." "Verifica que los archivos generados cumplen la estructura definida." "Comprueba que los enlaces internos son válidos." "Documenta cualquier limitación o funcionalidad que no hayas podido verificar." "No afirmes que una integración funciona si no la has probado."

## Tasks

| ID | Specs | Scope | Route | Status | Commit |
|---|---|---|---|---|---|
| T1 | S1,S7,S8 | Phase 1: scaffold, settings, errors, URL security, yt-dlp metadata, MCP server (`inspect_video`, `get_video_metadata`) | inline | done (66 tests green, live metadata check) | 906f59e |
| T2 | S1,S3,S7 | Phase 2: captions parsing, provider interface, Gemini, Whisper.cpp, media, SQLite jobs, transcript paging, temp cleanup | inline | done (97 tests green; live: captions, whisper Vulkan, provider→whisper fallback) | 3c772a4 |
| T3 | S1,S2,S5 | Phase 3: vault adapter (safe paths, atomic writes, locks), frontmatter, article/transcript rendering, idempotency, guidelines | inline | done (150 tests green; live: real captions job → article + transcript in a scratch vault, existing-article detection) | 6d92bf5 |
| T4 | S4,S5 | Phase 4: vault index/search, duplicates, relations, proposals/apply, concept notes, related documents | inline | done (165 tests green; MCP tools exercised in-process) | f95cd00 |
| T5 | S2,S6,S8,S9 | Phase 5: client config (Claude Code, Antigravity), agent skill, Base dashboard, doctor, README, Whisper Vulkan check, live checks | inline | done (179 tests; live: Claude Code + Antigravity tool calls, stdio E2E on a vault copy, independent security verifier) | 3d9c0ad + fix commit |

Route evidence: no Writer trigger reason (units share models and are written sequentially by the parent); one independent verifier at the feature end for Risk item 2 (vault path guards, URL/SSRF guards, secrets).

## Log

- **L1 (2026-12-02, original request, verbatim):**

> Actúa como un Senior Software Architect y Full-Stack Engineer especializado en MCP, agentes de IA, Python y Obsidian. [SPEC.md](SPEC.md)
>
> Quiero que implementes íntegramente el sistema descrito en el documento `obsidian-video-knowledge-system-agent-spec.md`.
>
> El documento es la especificación funcional y técnica de referencia. Léelo completo antes de empezar.
>
> ## Objetivo
>
> Construir un sistema local que permita enviar directamente desde el chat de Claude Code o Antigravity una URL de YouTube o X y convertir su contenido en un artículo Markdown bien desarrollado, almacenarlo en mi bóveda de Obsidian y conectarlo automáticamente con documentos relacionados.
>
> ## Instrucciones de implementación
>
> 1. Inspecciona primero el entorno de desarrollo, las herramientas instaladas y los directorios disponibles.
> 2. Analiza la especificación y detecta posibles incompatibilidades o decisiones técnicas que necesiten adaptación.
> 3. Diseña una arquitectura modular, mantenible y desacoplada de cualquier proveedor de IA.
> 4. Implementa el servidor MCP y todas las herramientas necesarias.
> 5. Implementa los adaptadores de extracción de vídeos, transcripción y procesamiento mediante IA.
> 6. Implementa la integración con Obsidian y el sistema de relaciones entre documentos.
> 7. Configura la integración MCP para que pueda utilizarse desde Claude Code y Antigravity.
> 8. Implementa pruebas y verifica las funcionalidades principales.
>
> ## Requisitos especialmente importantes
>
> **Independencia de proveedores**
>
> No quiero que el sistema dependa exclusivamente de Gemini, Claude o cualquier otro proveedor.
>
> Implementa una interfaz común para los proveedores de transcripción y procesamiento. Investiga qué capacidades reales ofrece cada API.
>
> No confundas Claude Code o Antigravity con un proveedor de transcripción: son entornos de agentes que pueden utilizar herramientas y servicios externos.
>
> No simules capacidades que un proveedor no tenga. Cuando una integración no esté disponible, utiliza un adaptador alternativo.
>
> **Knowledge Graph**
>
> Este componente es prioritario.
>
> Cada artículo nuevo debe analizarse frente al conocimiento existente en Obsidian.
>
> El sistema debe:
> - Encontrar documentos relacionados semánticamente.
> - Identificar conceptos ya existentes.
> - Detectar conceptos nuevos que merezcan una nota propia.
> - Crear enlaces `[[wikilinks]]` entre documentos.
> - Identificar relaciones como `extends`, `supports`, `contradicts`, `explains` y `related_to`.
> - Detectar posibles duplicados.
> - Actualizar las relaciones existentes sin destruir información.
> - Mantener la procedencia de las afirmaciones y referencias a sus fuentes.
>
> No quiero enlaces arbitrarios por compartir palabras clave. Las relaciones deben tener una justificación semántica.
>
> **Experiencia de usuario**
>
> El flujo final debe ser:
>
> 1. Pego una URL directamente en el chat del agente.
> 2. El agente llama a la herramienta MCP correspondiente.
> 3. El sistema obtiene y procesa el contenido.
> 4. Se genera un artículo completo en castellano.
> 5. Se buscan documentos relacionados.
> 6. Se crean las relaciones y enlaces necesarios.
> 7. Se guarda todo en Obsidian.
> 8. El agente me devuelve únicamente el resultado y la ruta de los documentos creados.
>
> No quiero extensiones de navegador, carpetas Inbox ni procesos manuales para capturar vídeos.
>
> Voxtype debe seguir siendo independiente y utilizarse exclusivamente para dictado de voz al agente.
>
> ## Forma de trabajar
>
> Implementa el proyecto por fases, siguiendo el orden de la especificación.
>
> No te limites a generar archivos de ejemplo o pseudocódigo. Quiero una implementación real.
>
> Prioriza:
> - Arquitectura modular.
> - Código limpio y tipado.
> - Interfaces bien definidas.
> - Configuración mediante variables de entorno y archivos de configuración.
> - Gestión correcta de errores y reintentos.
> - Logs útiles sin información sensible.
> - Seguridad en el acceso a la bóveda y en la descarga de URLs.
> - Pruebas automatizadas.
> - Documentación de instalación para Arch Linux / Omarchy.
>
> No introduzcas dependencias innecesarias ni construyas funcionalidades que no aporten valor al objetivo.
>
> No sobrescribas notas existentes sin comprobar su contenido. No modifiques documentos relacionados automáticamente cuando no tengas suficiente confianza en la relación: registra la propuesta para revisión.
>
> ## Verificación
>
> Al terminar cada fase:
> - Ejecuta las pruebas correspondientes.
> - Comprueba que las herramientas MCP funcionan.
> - Verifica que los archivos generados cumplen la estructura definida.
> - Comprueba que los enlaces internos son válidos.
> - Documenta cualquier limitación o funcionalidad que no hayas podido verificar.
>
> No afirmes que una integración funciona si no la has probado.
>
> ## Resultado final
>
> Quiero un proyecto completamente implementado que incluya:
>
> - Servidor MCP.
> - Adaptadores de proveedores.
> - Sistema de extracción y transcripción.
> - Generación de artículos.
> - Integración con Obsidian.
> - Knowledge Graph.
> - Configuración para Claude Code y Antigravity.
> - Instalación y configuración para Arch Linux / Omarchy.
> - Pruebas automatizadas.
> - Documentación técnica.
>
> Empieza inspeccionando el entorno y después implementa las fases hasta conseguir un sistema funcional. No te detengas después de presentar el plan inicial.

- **L2 (environment):** Omarchy, Python 3.14.10, uv 0.13.12, yt-dlp 2026.11.23 (solves YouTube JS challenges with node), ffmpeg n9.1, Claude Code 2.1.334, Antigravity CLI `agy` 1.2.10 (`agy mcp add`), Obsidian 1.15.1, vault `~/Documentos/Obsidian Vault` (1 note), Voxtype 1.3.2 (left untouched), RX 6750 XT (RADV). No `whisper-cli`, no `GEMINI_API_KEY`. RDD globally off.
- **L3 (research, adaptation decisions):** MCP Python SDK is 2.3.0 (`from mcp.server.mcpserver import MCPServer`; FastMCP import path removed). Gemini docs: `gemini-3.5-transcribe` exists but is invoked through the Interactions API (`transcription_config`); general multimodal models transcribe through `generate_content` with Files API (2 GB/file, 48 h retention, delete supported), inline limit 20 MB, YouTube URL input is preview and public-only. Decision: Gemini adapter uses the documented `generate_content` + Files API path with a configurable model; the Interactions transcribe endpoint is not implemented because its output contract cannot be verified without a key. `save_video_article` takes `job_id` and writes the stored transcript verbatim (agent never re-sends the transcript). Typed relations persisted as Obsidian list properties (`extends: ["[[X]]"]`) so Markdown stays the source of truth. Whisper.cpp built from source in `~/src/whisper.cpp` with locally installed Vulkan/SPIRV headers (no sudo).
- **L4 (2026-12-02, user, verbatim):** "Stop the iteration to continue later"
- **L5 (progress at stop):** Written, uncommitted on `feat/video-knowledge-mcp`: `pyproject.toml` (deps mcp 2.3.0, pydantic, pyyaml, google-genai; dev pytest/pytest-asyncio/ruff), `src/video_knowledge_mcp/{__init__,__main__,cli,server,container,settings,errors,models,logging_setup,procs}.py`, `video/{url_parser,metadata,extractor}.py`, `tools/{common,video_tools}.py`; tests `tests/{conftest,fakes}.py`, `tests/unit/test_{url_parser,metadata,extractor,settings}.py`, `tests/integration/test_server_phase1.py`, fixtures `tests/fixtures/ytdlp_{youtube,x}.json`. Live check passed: metadata + caption selection for two YouTube URLs through `YtDlpExtractor` with `--use-extractors youtube`. Not done yet: `uv run pytest` / `ruff` never run; `doctor.py` (imported lazily by `cli.py`) not written; `container.find_existing_article` returns None until T3. whisper.cpp built with Vulkan at `~/src/whisper.cpp/build/bin/whisper-cli`, model `~/src/whisper.cpp/models/ggml-large-v3-turbo-q5_0.bin` (GPU use not yet verified). No client config touched yet.
- **Next step:** run `uv run pytest` and `uv run ruff check`, fix failures, write `doctor.py`, commit T1 (`feat: add MCP server with video inspection tools`), then T2.
- **L6 (2026-12-02, user, verbatim):** "Sigue"
- **L7 (T1/T2 evidence):** T1 committed 906f59e (66 tests). T2 committed 3c772a4 (97 tests, ruff clean). Live MCP run on `jNQXAC9IVRw`: strategy captions → manual captions; local → whisper.cpp large-v3-turbo-q5_0 on Vulkan; provider → Gemini skipped (no key) → whisper fallback; temp job dirs removed. Whisper on RX 6750 XT: 1.76 s vs 15.5 s CPU for jfk.wav (11 s). Gemini adapter verified only against a simulated client (no API key available). `init-vault` needs `vault/dashboard.py` (T5).
- **L8 (T3 evidence):** Vault adapter: `VaultPaths` (rejects absolute, `..`, NUL, protected folders, escaping symlinks, writes through symlinks), atomic create via `os.link` (never clobbers), hash-guarded replace, asyncio+fcntl locks outside the vault (refused if inside). `save_video_article(job_id, …)`: transcript written first from storage, article second, transcript rolled back on failure; existing article → `exists` (no write) unless `update_existing`; update replaces only if the note still has the sha256 this server recorded, otherwise a `(rev N)` note is created and the original is left untouched. Relations: validated against the index (not found / ambiguous / thin justification / contradicts without claims → rejected), below `link_threshold` → pending callout with plain paths (no graph link). Transcript text neutralized (`[[`, `]]`, `%%`). Dates written as unquoted YAML dates. Fixed: `VaultIndex.resolve` treated a bare name as an exact root path, hiding ambiguous stems; `get_job_status` returned `method: null`. Live: `jNQXAC9IVRw` captions job → article + transcript with mutual links in a scratch vault; `inspect_video` then reports the existing article; job temp dir removed.
- **L9 (T4 evidence):** BM25 search over weighted fields (title/aliases ×3, tags/headings/concepts/topics ×2, summary/body ×1) with folder/tag/type filters and snippets; `find_related_notes` ranks by text, concept-note names, shared `concepts` and mentions, never returns transcripts, and maps each concept to existing notes (concepts without a note listed); duplicates by exact name/alias, normalized tokens, SequenceMatcher ≥ `duplicate_similarity_threshold`, token overlap and same concepts. Backlinks: appended only to the managed section, deduplicated per (target, relation type), automatic only when confidence ≥ `backlink_min_confidence`, type not `contradicts`/`related_to` and approval not required; everything else (and relations below `link_threshold`) becomes a proposal in SQLite (`apply_graph_changes`, `list_graph_proposals`). Server edits keep the recorded article hash in sync, so a later update still replaces in place. `review_status` flipped by a one-line frontmatter edit. Concept notes: exact duplicate refused (`duplicate_detected`), similar names or confidence below `create_concept_note_threshold` → proposal; sources must exist; folder segments sanitized. `get_related_documents` reads frontmatter relations, relation lines and backlink sections in both directions. Deviations from SPEC §5.2 signatures: `propose_graph_changes` takes justified `relations` (semantic decision stays with the agent) instead of raw `candidate_paths`; added `list_graph_proposals` for the review workflow. Fixed during T4: English plural normalization (`memories`→`memory`) for duplicate detection; dedupe by target only would have dropped a `contradicts` line after `supports`.
- **L10 (T5 evidence):** Real config `~/.config/video-knowledge-mcp/config.toml` (vault, whisper.cpp Vulkan). `doctor`: all OK except Gemini key missing (warn) and agent_native unsupported (warn). Backups before editing client configs: `~/.claude.json.bak-video-knowledge-20261202`, `~/.gemini/config/mcp_config.json.bak-video-knowledge-20261202`, `~/.gemini/antigravity-cli/mcp_config.json.bak-video-knowledge-20261202`. Claude Code: `claude mcp list` → Connected; `claude -p` called `get_article_guidelines`. Antigravity: `agy mcp add` (writes `~/.gemini/config/mcp_config.json`), entry copied to `~/.gemini/antigravity-cli/mcp_config.json`; headless call needs the `mcp` permission (auto-denied in print mode), verified once with `--dangerously-skip-permissions` in /tmp. Skill `skills/video-knowledge` linked into `~/.agents/skills`, `~/.claude/skills`, `~/.gemini/skills`. `init-vault` on the real vault created only the four folders and `05 - Dashboards/Video Library.base`. Stdio E2E (exact client command) on a copy of the vault: 19 tools listed; local (whisper Vulkan) and auto (captions) jobs; find_related → save (backlink applied) → create_concept_note → get_related_documents → re-save `exists`; all wikilinks resolve. Fixed: YAML anchors for repeated date objects. Independent verifier (Risk item 2): URL/SSRF PASS; FAIL tracebacks bypassed log redaction; partials (symlink into protected folder, case/nested protected names, 255-byte names, `\r`/U+2028 in transcript text, unescaped creator metadata, child env denylist, `\` in host, non-ASCII digits in X ids, temp dir in vault only checked by doctor). One correction batch fixed all with regression tests (179 passed). Not fixed (documented): check-then-write TOCTOU needs a concurrent local process in the vault.
- **L11 (2026-12-02, user, verbatim):** "Haz la prueba con este video https://www.youtube.com/watch?v=to4Me479A2s"
- **L12 (real-vault evidence):** The first run picked the `bn-orig` automatic track: the video is auto-dubbed, so YouTube exposes many `xx-orig` tracks and the first one was taken. Fixed `caption_tracks` to use the declared `info.language` (single `-orig` key only as fallback), with a regression test (180 passed). Stdio run with the real config: job `de78b3f9c9b6`, auto captions in `en`, 489 segments. `find_related_notes` returned no candidates (the vault has no other notes), so no relations, backlinks or concept notes were written. `save_video_article` created the article and the transcript in the real vault, with links between them that resolve.
- **L13 (2026-12-02, user, verbatim):** "El artículo final debería estar enfocado en crear el artículo basado en un lector y no tantas marcas de tiempo. A lo mejor sí dejan las marcas de tiempo por capítulo pero la finalidad principal es leerlo. [...] En este caso no se ha hecho nada en Knowledge." / "Dependiendo del artículo debería crearse una estructura u otra. No es lo mismo un vídeo de información como el que te acabo de pasar a otro tipo de artículo." / "Yes, lets try this way"
- **L14 (evidence):** 09d3a65 adds the following.
  - Guidelines: a common part (an "En resumen" callout, one timestamp per chapter heading, prose by default, Conceptos clave as wikilinks, a collapsed "Sobre esta fuente" callout) plus one template per `article_type`: informative, tutorial, interview, talk, review, news, other.
  - Concept evaluation is now a required step, with a concept-note template.
  - `save_video_article(article_type)` stores the type in the frontmatter.
  - The server moves a trailing `[MM:SS]` off each heading into a `[▶ MM:SS](url&t=Ns)` line below it, and leaves code fences alone.
  - The Base gains a "Por tipo" view.
  - Tests: 183 passed (RED observed for article_type and chapter links).
  - Real vault:
    - The article was regenerated with `update_existing`. The server reported `updated` because the note was untouched.
    - Five chapters link to the video; no inline timestamps remain.
    - Three concept notes were created in `02 - Knowledge/Agentes de IA/`; all wikilinks resolve.
    - The real `Video Library.base` was not updated: Obsidian reformatted it, so it no longer matches the template, and the new view has to be added by hand.
