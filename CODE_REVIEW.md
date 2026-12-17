# Codebase Review & Improvement Roadmap

> Review of `video-knowledge-mcp` (`src/video_knowledge_mcp/`, `skills/`, `README.md`, and `pyproject.toml`).

---

## Executive Summary

The architecture of `video-knowledge-mcp` is notably disciplined: separating extraction/storage from agent-side writing, hash-guarded non-destructive vault mutations, and typed relation proposals are strong foundations.

This review documents **verified bugs** (grouped by severity with exact file/line references and concrete fixes) and **high-leverage product & architectural improvements** to elevate the project from a safe URL-to-Markdown pipeline into a living Obsidian second brain.

---

## 1. High-Severity Bugs & Fixes

### Transcription, Jobs & Process Management

#### 1. Unhandled `_Truncated` crashes Gemini YouTube URL transcription
- **Location:** `src/video_knowledge_mcp/transcription/gemini.py:147-160`, `209-216`, `311-312`
- **Root Cause:** `_generate()` raises `_Truncated` when `_finish_reason(response) == "MAX_TOKENS"`. `_transcribe_chunk()` catches `_Truncated` to halve the audio chunk, but `_transcribe_url()` does not catch it, and `transcribe()` only catches `VideoKnowledgeError`. On dense/long YouTube windows (`chunk_seconds=900`), `_Truncated` escapes to `JobManager._run()` as `INTERNAL_ERROR` instead of splitting the window or falling back to audio upload.
- **Fix:** Catch `_Truncated` in `_transcribe_url()` and recursively halve `(offset, length)` down to `_MIN_CHUNK_SECONDS` (matching `_transcribe_chunk()`), or convert `_Truncated` into `VideoKnowledgeError(ErrorCode.PROVIDER_FAILED, ...)` so `transcribe()` falls back to audio upload.

#### 2. `idempotency_key` is unused on job reuse & `jobs_for_source()` ordering is non-deterministic
- **Location:** `src/video_knowledge_mcp/jobs/manager.py:107-115`, `136-140`; `src/video_knowledge_mcp/jobs/repository.py:147-162`
- **Root Cause:** `JobManager.start()` computes `key = idempotency_key(ref.platform, ref.video_id, vault, revision)` (encoding `vault` and `PIPELINE_VERSION`), but then calls `_latest_reusable(ref)` which only filters by `(platform, video_id)`. `Repository.find_reusable_job(idempotency_key)` is dead code, so switching vaults or bumping `PIPELINE_VERSION` reuses stale jobs. Additionally, `jobs_for_source()` orders by `ORDER BY created_at DESC` without `rowid DESC`; because `now_iso()` truncates microseconds, `force=True` within the same second has indeterminate ordering.
- **Fix:** Call `self._repo.find_reusable_job(key)` in `JobManager.start()` when `not force`, and add `, rowid DESC` to `jobs_for_source()`.

#### 3. Subprocess cancellation leaks zombies; Windows `_kill()` blocks the event loop
- **Location:** `src/video_knowledge_mcp/procs.py:144-146`, `163-184`
- **Root Cause:**
  1. `except asyncio.CancelledError:` calls `_kill(process)` and re-raises without reaping (`await process.wait()`), leaving zombie processes on POSIX and unclosed transport warnings.
  2. On Windows, `_kill()` calls synchronous `subprocess.run([_taskkill(), ...], timeout=10)` inside an `async` function, blocking the entire event loop for up to 10 seconds.
  3. On POSIX, `PermissionError` from `os.killpg(process.pid, 9)` is suppressed without falling back to `process.kill()`.
- **Fix:** Make `_kill()` async (using `asyncio.create_subprocess_exec` for `taskkill.exe` on Windows), fall back to `process.kill()` if `os.killpg` fails, and reap the process in the `CancelledError` handler before re-raising.

#### 4. `yt-dlp --max-filesize` skip is misclassified as non-fatal `EXTRACTION_FAILED`
- **Location:** `src/video_knowledge_mcp/video/extractor.py:168-196`, `280-286`
- **Root Cause:** When `yt-dlp` skips an oversized download due to `--max-filesize`, it exits with `returncode == 0`. `_classify_failure()` only runs when `returncode != 0`, so `download_audio()` raises `ErrorCode.EXTRACTION_FAILED` instead of `ErrorCode.LIMIT_EXCEEDED`. Since `EXTRACTION_FAILED` is not in `JobManager._FATAL_CODES`, `JobManager` falls back to the next provider and runs `yt-dlp` again on the same oversized video.
- **Fix:** Inspect `result.stdout_text` / `result.stderr_text` for `"file is larger than max-filesize"` (case-insensitive) before raising `EXTRACTION_FAILED`, and raise `ErrorCode.LIMIT_EXCEEDED`.

---

### Vault, Frontmatter & Knowledge Graph

#### 5. `frontmatter.set_list()` silently creates duplicate YAML keys on trailing whitespace
- **Location:** `src/video_knowledge_mcp/vault/frontmatter.py:141-167`
- **Root Cause:** `re.compile(rf"^{re.escape(key)}:(?:[ \t]+(\S.*))?$")` fails to match a key with trailing spaces/tabs after the colon (e.g., `topics:   \n  - AI\n`). The loop finishes with `updated = None` and appends a **second** `topics:` key. Verification passes because `yaml.safe_load()` silently overwrites duplicate keys, writing duplicate-key YAML to disk.
- **Fix:** Change the regex to `rf"^{re.escape(key)}:[ \t]*(\S.*)?$"` and reject duplicate top-level keys during verification.

#### 6. `frontmatter.set_scalar()` corrupts block scalars and can edit body text if frontmatter is unclosed
- **Location:** `src/video_knowledge_mcp/vault/frontmatter.py:84-103`
- **Root Cause:** Line 97 only bails out on block values when `match.group(1) is None and following.startswith((" ", "-"))`. For block scalars (`review_status: |\n  pending`), `match.group(1)` is `"|"`, so only line 1 is replaced, leaving orphaned indented lines and invalid YAML. It also skips `split(text)` validation (allowing edits inside note bodies if frontmatter is unclosed) and does not reject `\r` in `value`.
- **Fix:** Validate with `split(text)` first, reject `"\r" in value`, return `None` whenever the following line is indented regardless of `match.group(1)`, and re-parse to verify only `key` changed.

#### 7. Topic hub creation collides with new note stems, producing ambiguous wikilinks
- **Location:** `src/video_knowledge_mcp/articles.py:276-294`, `src/video_knowledge_mcp/knowledge/concepts.py:111-125`, `src/video_knowledge_mcp/knowledge/synthesis.py:113-146`
- **Root Cause:** Saving an article, concept, or synthesis titled `"RAG"` with a new topic `"RAG"` creates both `Topics/RAG.md` and `Articles/RAG.md` (or `Knowledge/RAG/RAG.md`). Because `_plan()` runs before `topics.resolve()` (or doesn't account for the newly created hub), `[[RAG]]` becomes ambiguous and `VaultIndex.resolve_link("RAG")` returns `None`.
- **Fix:** Resolve/create topic hubs *before* planning the note path, or emit full-path wikilinks whenever stems collide.

#### 8. `GraphService.apply()` never refreshes `VaultIndex` and treats `change_ids=[]` as "all changes"
- **Location:** `src/video_knowledge_mcp/knowledge/graph.py:321-343`, `src/video_knowledge_mcp/articles.py:398-413`
- **Root Cause:**
  1. `GraphService.apply()` never refreshes `self._index`. After a server restart, `ArticleService.track_rewrite()` sees `self._index.get(path) is None` and silently skips updating `article_sha256` in SQLite—causing the next `update_existing=True` save to falsely treat the server's own edit as manual and create a spurious `(rev 2)` note.
  2. Line 325 computes `selected = set(change_ids or [c.change_id for c in proposal.changes])`. Passing `change_ids=[]` is falsy and applies/rejects *every* change in the proposal.
- **Fix:** Refresh `self._index` (or read frontmatter directly) in `track_rewrite()`, refresh in `GraphService.apply()`, and use `set(change_ids) if change_ids is not None else {...}`.

#### 9. Video transcripts miss Obsidian plugin-injection neutralization
- **Location:** `src/video_knowledge_mcp/articles.py:616-635`, `761-764`
- **Root Cause:** `render_web_source()` uses `_neutralize_markdown()` / `_neutralize_web()` to defuse Templater tags (`<%`), Dataview inline queries, active HTML (`<script>`, `<iframe>`, `<svg>`), and callout-nested `dataviewjs` fences. `render_transcript()` only calls `_neutralize()`, which escapes `[[`, `]]`, and `%%`. Also, `transcript.language` is not passed through `_language_code()`.
- **Fix:** Use `_neutralize_web()` for untrusted single-line video text (title, speaker, caption blocks, notes) and `_language_code()` for `transcript.language`.

---

### Web, PDF, Doctor & MCP Tools

#### 10. URL normalization mutates query encoding on live requests & redirects
- **Location:** `src/video_knowledge_mcp/web/url.py:53-56`, `src/video_knowledge_mcp/web/fetcher.py:160`
- **Root Cause:** `_normalize()` parses queries with `parse_qsl` and rebuilds them with `urlencode`, converting `%20` to `+`, `?flag` to `?flag=`, and re-encoding characters like `/`, `:`, `,`. Because this runs on the live request URL and every redirect `Location`, presigned URLs (S3/CloudFront/GCS SigV4) fail with HTTP 403.
- **Fix:** Preserve raw query strings on HTTP requests and redirect hops (filter tracking parameters on raw `&` segments without decoding/re-encoding surviving segments), and reserve full canonicalization for `page_id_for()`.

#### 11. DNS rebinding TOCTOU & unbounded streaming decompression bomb
- **Location:** `src/video_knowledge_mcp/web/fetcher.py:194-212`, `259-262`
- **Root Cause:**
  1. `_check_host()` resolves DNS separately from `client.stream("GET", current)`, permitting TTL=0 DNS rebinding to private/metadata IPs.
  2. `_read_limited()` iterates `response.aiter_bytes()`, which yields already-decompressed chunks; a small gzip/deflate bomb can OOM the process before `len(body) > limit` executes.
- **Fix:** Use a custom transport that resolves DNS once, validates IPs, and connects directly to the validated IP with TLS SNI preserved; bound decompression incrementally via `aiter_raw()` + `zlib.decompressobj().decompress(chunk, max_length=remaining)`.

#### 12. `doctor._version()` ignores non-zero exit codes
- **Location:** `src/video_knowledge_mcp/doctor.py:27-35`
- **Root Cause:** `_version()` returns the first line of `stdout` or `stderr` without checking `result.returncode`. A broken binary exiting `127` (e.g., missing `node` or shared library) is reported as `[OK  ]` with its error message as the version string.
- **Fix:** Require `result.returncode == 0` (with an explicit `ok_codes` override only for tools that intentionally exit non-zero on version flags).

#### 13. `extract_file()` ignores `[web] enabled = false`, and `pdf.text_blocks()` breaks on Windows CRLF
- **Location:** `src/video_knowledge_mcp/web/service.py:99-113`, `src/video_knowledge_mcp/web/pdf.py:42`
- **Root Cause:** `extract_file()` never checks `self._settings.web.enabled`. In `pdf.py`, `re.split(r"\n[ \t]*\n", page)` does not match `\r\n\r\n` emitted by Windows `pdftotext`, collapsing entire PDF pages into a single block.
- **Fix:** Add the `if not self._settings.web.enabled:` guard to `extract_file()`, and normalize `\r\n` / `\r` to `\n` in `text_blocks()`.

#### 14. MCP tool schema minimums contradict service-layer minimums & untrusted-content framing is inconsistent
- **Location:** `src/video_knowledge_mcp/tools/synthesis_tools.py:86,94`, `src/video_knowledge_mcp/tools/knowledge_tools.py:399`, `src/video_knowledge_mcp/tools/video_tools.py:34-61,78-148`, `src/video_knowledge_mcp/tools/prepare_tools.py:23-46`
- **Root Cause:**
  1. `save_synthesis_note` advertises `content min_length=50` and `source_paths min_length=1` in schema while `SynthesisService` hard-enforces `300` and `2`; `create_concept_note` advertises `min_length=50` while `ConceptService` enforces `150`.
  2. `get_video_metadata` (up to 4,000-char description), `inspect_video`, `extract_web_page`, `search_vault`, `find_related_notes`, and `prepare_article` return untrusted third-party/vault text without an untrusted-content notice or structural delimiters.
- **Fix:** Export service constants into tool `Field(min_length=...)` annotations, and add consistent untrusted-content notices and structural delimiters across all text-returning tools.

---

## 2. Medium-Severity Bugs & Fixes

### SQLite, Concurrency & Lifecycle
- **`PRAGMA journal_mode=WAL` before `busy_timeout`:** `src/video_knowledge_mcp/jobs/repository.py:104-105` executes `WAL` with `busy_timeout=0`, failing immediately under multi-process contention. **Fix:** Run `PRAGMA busy_timeout=5000` first.
- **`cleanup_temp()` clobbers sibling processes:** `src/video_knowledge_mcp/jobs/manager.py:81-94` deletes dirs not in `self._tasks` immediately when `keep_audio_days=0` (default) and doesn't catch `FileNotFoundError` on `path.stat()`. **Fix:** Check DB for active jobs (or enforce a minimum grace period) and guard `stat()`.
- **`JobManager._events` memory leak:** `src/video_knowledge_mcp/jobs/manager.py:130-133` allocates an `asyncio.Event` per job but never pops it on completion. **Fix:** Pop in `_run()`'s `finally` block after terminal `_notify()`.
- **`AppContainer` creates `state.db` before vault validation & leaks connection on startup error:** `src/video_knowledge_mcp/container.py:36`, `src/video_knowledge_mcp/server.py:83-88`. **Fix:** Validate `state_db.parent` / `temp_dir` are outside the vault before opening SQLite, and close resources if `startup()` raises.
- **`web/service.py` concurrent `revision` race:** `src/video_knowledge_mcp/web/service.py:65-67,182-184` reads `previous` before `await extract(...)`, allowing concurrent calls for the same URL to compute identical `revision` / `idempotency_key`. **Fix:** Compute `revision` atomically inside `_store()` or lock per `page_id`.

### Media, Captions & Transcription
- **`MediaProcessor.probe()` crashes on `"N/A"` fields or invalid JSON:** `src/video_knowledge_mcp/video/media.py:57-72` runs unguarded `int(stream["sample_rate"])` / `int(stream["channels"])` and `json.loads()`. **Fix:** Parse safely returning `None` on `"N/A"`/`ValueError`, and catch `JSONDecodeError`.
- **Missing duration (`None`) breaks chunking, Gemini splitting & duration limits:** `src/video_knowledge_mcp/video/media.py:110-115`, `src/video_knowledge_mcp/transcription/gemini.py:263-270`, `src/video_knowledge_mcp/jobs/manager.py:292,302`. **Fix:** Probe converted audio when source duration is `None` and re-check `max_video_duration_minutes`.
- **Caption parsing bugs:**
  - `src/video_knowledge_mcp/transcription/captions.py:57` doesn't strip UTF-8 BOM (`utf-8-sig`), breaking `parse_json3()` and line-1 VTT/SRT cues.
  - `src/video_knowledge_mcp/transcription/caption_formats.py:42-62` strips `<...>` from plain JSON3 text, crashes on non-dict JSON structures, and fails Pydantic validation on negative timestamps.
  - `src/video_knowledge_mcp/transcription/caption_formats.py:77-82` swallows the next cue's ID when separator lines contain spaces/tabs.
- **Gemini timeout & NaN handling:** `src/video_knowledge_mcp/transcription/gemini.py:348-359,401,415-472` doesn't retry `httpx.TimeoutException`, marks exhausted `TimeoutError` as `retryable=False`, and crashes on `NaN`/`Inf` timestamps.
- **`WhisperCppProvider` language & parse crashes:** `src/video_knowledge_mcp/transcription/whisper_cpp.py:66-74,103,130-142` passes regional codes (`en-US`) directly to `whisper-cli -l` (rejected) and lacks `errors="replace"` / JSON error handling / negative offset clamping.
- **`procs.child_env()` strips `DBUS_SESSION_BUS_ADDRESS` and is case-sensitive on Windows:** `src/video_knowledge_mcp/procs.py:56-92` breaks Linux `--cookies-from-browser` for Chromium/Chrome/Brave (via `"SESSION"` marker) and can leak custom secret env vars on Windows when casing differs.
- **Obfuscated IP literals bypass `validate_public_url()`:** `src/video_knowledge_mcp/video/url_parser.py:87-94` lets decimal/hex/octal/short IPv4 literals pass `ipaddress.ip_address()`.

### Vault, Articles & Knowledge Graph
- **`FilesystemVault.read_note()` strips CRLF and corrupts invalid UTF-8 on edit:** `src/video_knowledge_mcp/vault/filesystem.py:155,271` uses universal newlines + `errors="replace"`, rendering CRLF-preservation dead code and writing `\ufffd` back to disk on non-UTF-8 files.
- **Symlink & case-sensitivity edge cases:**
  - `src/video_knowledge_mcp/vault/filesystem.py:192-195` uses case-sensitive lock keys (breaks macOS/Windows serialization).
  - `src/video_knowledge_mcp/vault/paths.py:108-127` skips dangling symlinks in `resolve()` and resolves note symlinks in `relative()` (causing `VaultIndex` stem collisions); `iter_note_paths()` doesn't check `is_excluded()` on symlink targets or catch `ELOOP`.
- **Frontmatter BOM bug:** `src/video_knowledge_mcp/vault/frontmatter.py:86-88,123-125` fails on UTF-8 BOM notes even though `split()` accepts them.
- **`markdown.remove_section()` ignores fenced code blocks:** `src/video_knowledge_mcp/vault/markdown.py:120-133` treats `#`/`##` inside code blocks as real headings.
- **Article revision & self-relation bugs:**
  - `src/video_knowledge_mcp/articles.py:233,520-581` checks `revision_of` in `find_existing()` but never writes it, causing `(rev 2)` to sort ahead of the original note.
  - `src/video_knowledge_mcp/articles.py:481-494` stacks `(rev 2) (rev 2)` on transcript re-runs and ignores `source_platform`.
  - `src/video_knowledge_mcp/articles.py:265` omits `source_path` in `resolve_relations()`, allowing self-relations/self-backlinks on updates.
- **Search, index & graph bugs:**
  - `src/video_knowledge_mcp/knowledge/search.py:112,151` repeats `title`/`concepts` for boosting, but `_bm25()` deduplicates terms with `set(terms)`, nullifying the boost.
  - `src/video_knowledge_mcp/knowledge/index.py:257-264,300-304` fails exact full-path link resolution when another note shares the path suffix (e.g., `Articles/Foo` vs `Archive/Articles/Foo`).
  - `src/video_knowledge_mcp/knowledge/topics.py:169-178` filters `note_type == "topic"` *after* `duplicates(..., limit=10)` truncates candidates.
  - `src/video_knowledge_mcp/knowledge/graph.py:345-380` updates only the body when applying `kind == "relation"`, leaving `related_notes` / `has_contradictions` frontmatter stale for Obsidian Bases.
  - `src/video_knowledge_mcp/knowledge/migrate.py:48-54` skips `web-article` notes and concept notes that already have plain-text topics.

### Web, X Articles, Batch, Settings & MCP Tools
- **Local PDF TOCTOU & event-loop blocking:** `src/video_knowledge_mcp/web/service.py:115-151,273-298` reads up to 500 MB + hashes synchronously on the event loop without `O_NOFOLLOW`/`fstat` size pre-check.
- **`_x_post()` false positive:** `src/video_knowledge_mcp/web/service.py:153-168` rejects any non-X URL containing `/i/article/`.
- **`x_article.py` validation & code-block bugs:** `src/video_knowledge_mcp/web/x_article.py:42-46,75-97,108,123-124` leaves `screen_name` unvalidated, crashes on non-dict `entity["data"]`, collides missing keys on `"None"`, and wraps every Draft.js `code-block` line in its own triple-backtick fence.
- **`start_batch()` fragility:** `src/video_knowledge_mcp/batch.py:53-90` only catches `VideoKnowledgeError` (unexpected exceptions abort the batch), deduplicates exact strings only, misclassifies `<url>` as `unknown`, and calls FxTwitter before checking `find_existing_article()`.
- **`doctor.py` gaps:** `src/video_knowledge_mcp/doctor.py:88,127` checks `defuddle` without `[web] node_binary` on `PATH` and omits `.expanduser()` on `VIDEO_KNOWLEDGE_ENV_FILE`.
- **Conflicting `next_step` hints & broken chunk hint:** `transcript_tools.py:70-76` and `web_tools.py:44-46,57,88` tell agents to call `get_transcript()` instead of `prepare_article()` (causing duplicate 60k-char fetches), while `prepare_tools.py:120` and `skills/video-knowledge/SKILL.md:48` say `get_transcript_chunk(next_offset)` omitting `job_id`.
- **Pagination & input validation gaps:** `_page()` (`transcript_tools.py:199-237`) permits `offset > 0` on empty blocks and allows a single large block to blow past the char budget; whitespace-only strings bypass `min_length` in `save_article`, `create_concept_note`, and `save_synthesis_note`; `get_related_documents` silently ignores `include_links=True` when `relation_types` is set (`graph.py:495`).
- **`settings.py` silent failures:** `src/video_knowledge_mcp/settings.py:337-369` silently ignores a missing explicit `--config` / `VIDEO_KNOWLEDGE_CONFIG` path, doesn't wrap `.env` reading in `try/except (OSError, UnicodeDecodeError)`, and lets a whitespace-only `VIDEO_KNOWLEDGE_VAULT_PATH` override a valid `[vault].path`.

---

## 3. Low-Severity Bugs & Doc Drift

- **Stale `README.md` Known Limitations:** `README.md:226,228` still state `"PDFs are not supported yet."` and `"Topic hubs do not list syntheses in their own section yet;"`, contradicting implemented features documented earlier in the file.
- **Hardcoded Arch Linux recovery hint:** `src/video_knowledge_mcp/video/extractor.py:96,290` tells all platforms to run `sudo pacman -Syu yt-dlp`.
- **Windows reserved names with extensions:** `src/video_knowledge_mcp/vault/paths.py:59` misses names like `CON.txt` (check `text.split(".", 1)[0].lower() in _RESERVED`).
- **Wikilink display sanitization:** `src/video_knowledge_mcp/vault/markdown.py:29-34` does not strip `[`, `]`, `|`, or `\n` from `display`.
- **Cache invalidation resolution:** `src/video_knowledge_mcp/knowledge/index.py:129-134` checks `st_mtime` alone instead of `(st_mtime_ns, st_size)`.
- **Silent PDF page truncation:** `src/video_knowledge_mcp/web/pdf.py:154` drops pages beyond `max_pdf_pages` without recording a note in `TranscriptResult.notes`.
- **HTML `<meta charset>` ignored:** `src/video_knowledge_mcp/web/fetcher.py:238-243` decodes headerless HTML as UTF-8, corrupting ISO-8859-1 / Windows-1252 pages.
- **Injected `transport` closed on first request:** `src/video_knowledge_mcp/web/fetcher.py:142-152` closes externally provided `transport` on exit of `async with AsyncClient`.
- **Log redaction gaps:** `src/video_knowledge_mcp/logging_setup.py:17,22` misses JSON-quoted `"api_key": "..."` and case-insensitive URL query params (`api_key`, `access_token`).
- **Undefined `"interrupted"` error code:** `src/video_knowledge_mcp/jobs/repository.py:173` writes `"interrupted"`, which is not in `ErrorCode`.
- **Dead code & minor schema polish:** Unused `compact()` (`tools/common.py:50`) and `TranscriptBlockOut` (`tools/transcript_tools.py:119`); inconsistent `existing_article` typing (`ExistingArticle` vs `dict[str, str]`).

---

## 4. How to Make the Project Idea Better

Right now, `video-knowledge-mcp` is an excellent, safe ingestion pipeline. To turn it into a genuinely compounding **personal knowledge system**, here are the highest-leverage improvements:

### A. Implement Local Hybrid Search (BM25 + Multilingual Embeddings)
- **Why:** `use_semantic_index` is already reserved in `KnowledgeSettings`, and this project has a uniquely strong need for it: **sources are frequently in English while articles and concepts are written in Spanish**. Pure BM25 misses cross-lingual matches and vocabulary drift (e.g., `"context engineering"` vs. `"gestión de contexto"`).
- **Idea:** Add an optional local embedding index stored in `state.db` (outside the vault, e.g., `sqlite-vec` or `fastembed` with a compact multilingual model like `multilingual-e5-small`), fused with BM25 via Reciprocal Rank Fusion (RRF). This immediately upgrades `find_related_notes`, `find_duplicate_notes`, and `vault-knowledge` Q&A.

### B. Make Contradictions & Knowledge Maintenance a First-Class Workflow
- **Why:** Typed relations (`contradicts`, `updates`, `extends`, `supports`) are the strongest differentiator over generic summarizers—but right now contradictions sit passively in frontmatter.
- **Idea:**
  1. Add a **`vault_review_queue`** tool that surfaces: pending graph proposals, open contradictions, orphan articles (no concepts/relations), and heavily cited concepts (3+ articles) that don't yet have a synthesis.
  2. When a new source `contradicts` or `updates` an existing article, proactively prompt the user to create a reconciliation synthesis or update the affected concept note.

### C. Evolve Concept Notes Over Time (Living Evergreen Notes)
- **Why:** Currently, `create_concept_note` writes a concept once, and future articles only append a one-line backlink to `## Vídeos y documentos relacionados`. The concept explanation itself never deepens as new sources arrive.
- **Idea:** Add a hash-guarded, approval-gated **`propose_concept_update`** workflow where the agent can propose targeted additions/refinements to an existing concept note when a new video/paper introduces a meaningful nuance, counterexample, or updated benchmark.

### D. Faster, Broader Ingestion & Configurable Language
1. **Bounded concurrent `start_batch` + `get_batch_status`:** Extract web/PDF pages in parallel (`asyncio.Semaphore(3)`) instead of serially, and provide a `get_batch_status(job_ids)` tool so agents can wait on an entire batch in one call.
2. **Opt-in YouTube playlists & podcast/RSS feeds:** Add a read-only `list_playlist(url)` / `list_feed(url)` helper that returns candidate items for the user to feed into `start_batch`.
3. **Configurable output language (`writing.language`):** Spanish is currently hardcoded across guidelines, section headings (`Vídeos y documentos relacionados`, `Fuentes`, `Síntesis`), and skills. Making the target language configurable (defaulting to `"es"`) opens the project to a much broader audience while preserving your exact Spanish workflow.

### E. Tighter MCP Agent Ergonomics & Reliability
1. **Unify post-extraction around `prepare_article(job_id)`:** Point every job-producing tool (`get_job_status`, `extract_web_page`, `extract_pdf_file`, `start_batch`) to `prepare_article(job_id)` to eliminate redundant 60k-char transcript reads.
2. **Trim `tools/list` token overhead:** Gate the legacy `save_video_article` alias behind a config flag (default off) so clients don't pay twice for the largest 13-parameter schema on every turn.
3. **Centralize core primitives:** Consolidate raw-preserving note editing (`FilesystemVault.edit_note`), Markdown fence parsing/sanitization, and a process-scoped SSRF-safe `WebFetcher` client closed in `AppContainer.shutdown()`.
