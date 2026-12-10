# Web articles: turn a blog or news URL into a linked Spanish article

Objective: accept web page URLs next to YouTube/X videos. The server fetches the page, extracts the main text with Defuddle, and the agent writes the Spanish article through the same writing, relations, topics and concepts flow that videos use.
Branch: `feat/web-articles`. Delivery: `ask-on-risk`. Test runner: `uv run pytest` (lint: `uv run ruff check src tests`).

## Specs

- **S1** — "yes, start with web articles", accepting the proposal "Accept any source, not just videos … The job still ends at "text ready", as it does now, so the whole writing and linking half is reused: Web articles and blog posts: use Defuddle". A pasted blog or news URL produces `Articles/<title>.md` in Spanish, with topics, typed relations and concept notes, exactly like a video.
- **S2** — Engine: "The one with the best result". Measured on 4 real pages (L4): Defuddle. The server runs the Defuddle CLI (`defuddle parse - --json`, HTML on stdin; see L7 for why not `--md`) and never lets Defuddle fetch the URL itself. A `<base href>` with the final URL is injected so relative links resolve. Missing Defuddle is a `doctor` WARN (web articles unavailable), never a FAIL.
- **S3** — Design (parent decision, security): the server fetches the page itself, safely.
  - Same URL rules as videos: http(s) only; no credentials, explicit ports, IP literals or local hosts.
  - Every host, including each redirect hop (at most 5), must resolve only to public addresses.
  - Timeout, maximum page size and HTML-only content type; HTTP errors are reported with a clear code.
  - YouTube/X URLs are refused as web pages, with a pointer to the video tools.
- **S4** — Design (parent decision): notes for a web page.
  - Article `Articles/<title>.md` with `type: web-article`, using the same property names as video articles where they apply (`creator` = author, `published_at`, `source_url`, `source_platform: web`, `source_id`), and no timestamps.
  - Source note `Sources/Web/<title> - Source.md` with `type: web-source` holding the extracted Markdown, linked both ways with the article. The page keeps its look; content that could act inside the vault is neutralized on every line, code included: a code-fence language outside a safe list (such as `dataviewjs`) becomes `text` in any container, and an invisible zero-width space breaks `[[`, `%%`, Templater `<%`, Dataview inline queries and active HTML tags. See L9 and L11.
  - Existing video notes, jobs and their formats are unchanged.
- **S5** — The same page (same URL after redirects and without tracking parameters) is not written twice: an existing article is reported, and it is replaced only with `update_existing`.
- **S6** — Tools: `extract_web_page(url, force=False)` fetches and extracts in one call and returns `job_id`, page metadata, `writing_profile` and `existing_article`. `get_transcript` / `get_transcript_chunk` read the page text (without timestamps). New generic `save_article(...)`; from the proposal: "Keep `save_video_article` as an alias so clients already set up keep working."
- **S7** — Design (parent decision): web articles appear in the Video Library dashboard and in topic hubs. New vaults get templates that list both types. Existing dashboards and hubs are upgraded only by an explicit `upgrade-bases` command with `--dry-run`, which rewrites only the generated filter line and skips customized files.
- **S8** — Search and graph treat `web-source` like `video-transcript` (never a related-note candidate or relation target) and `web-article` like `video-article`.
- **S9** — Docs: README, bundled skill, server instructions, writing guidelines (web section), config example and `doctor` describe the web workflow and the Defuddle install (`npm install -g defuddle`).

## Tasks

| ID | Specs | Route | Status | Commit |
|----|-------|-------|--------|--------|
| T1 | S2, S3 | delegated writer (Writer trigger a: parallel with T4, disjoint files; Risk item 2: URL/fetch safety; item 5: new declared dependency) | done | 90ca7ff, d357155 |
| T4 | S7 | delegated writer (Writer trigger a: parallel with T1; Risk item 1: edits existing vault notes) | done | e6dbe15, d357155, L12 fix(vault) commit |
| T2 | S1, S5, S6 | inline (depends on T1; Risk item 3: `_page` and `_next_step` are shared with video jobs) | done (save_article alias moves to T3) | cf96aa6 |
| T3 | S4, S5, S6 (save_article alias), S8 | inline (Risk item 3: articles.py, graph and search are shared with videos; item 2: neutralizing untrusted page content) | done | 37736da, 9458951 |
| T5 | S9 | inline (passive docs plus agent-facing instructions) | done | dbb95ab |

## Log

- **L1 (2026-12-10, user, verbatim):** "How would you improve the efficiency and changes that could make a huge improvement for this repo such as ways of using it create a new workflow for other articles, etc."
- **L2 (2026-12-10, user, verbatim):** "yes, start with web articles"
- **L3 (2026-12-10, user, verbatim, on the extraction engine):** "The one with the best result"
- **L4 (evidence, engine comparison):** trafilatura 2.4.0 against Defuddle 0.19.13 on four pages (Anthropic engineering, Simon Willison, martinfowler.com, Real Python).
  - Defuddle produced valid Markdown tables (`| --- |` row) and kept blank lines in code. trafilatura dropped the table separator row, so Obsidian shows those tables as plain text, and it removed blank lines inside code.
  - Boilerplate: trafilatura leaked a "recent posts" list (Willison), Defuddle leaked "Remove ads" and related posts (Real Python). Anthropic was a tie.
  - Result: Defuddle better on 2, trafilatura on 1, one tie. Defuddle chosen.
  - Defuddle on a local file leaves relative links unresolved; injecting `<base href>` fixes it (checked).
- **L5 (design):** jobs reuse the existing tables with `platform="web"` and `video_id=<page id>` (16 hex chars of sha256 of the normalized final URL), so the SQLite schema does not change. The page Markdown is stored as one segment per block. `PIPELINE_VERSION` is not bumped.
- **L6 (evidence, T1 + T4):**
  - T1 (writer): `web/url.py`, `web/fetcher.py`, `web/extractor.py`; shared URL validation `validate_public_url` extracted from `parse_video_url`; `run_command(input=...)`; `WebSettings`, `WebMetadata`, `PAGE_UNAVAILABLE`, doctor WARN; `httpx2` declared. Differential check of `parse_video_url` on 27 URLs: byte-identical before and after. Real Defuddle 0.19.13 checked on stdin with `<base>`.
  - T4 (writer): new dashboard and hub templates accept both types; `upgrade-bases [--dry-run]` in `knowledge/migrate.py`; `read_note` / `replace_note` take an optional `suffixes` (default `.md`, existing callers unchanged) so the `.base` dashboard reuses the hash-guarded write.
  - Both writers wrote some tests after the code, so RED was not observed for those parts.
  - Seam check: `uv run pytest`: 311 passed; ruff check and format: clean.
- **L7 (evidence, independent verifier on T1 + T4):** S3 PASS, S2 PARTIAL, S7 FAIL.
  - S7 blocker: `upgrade-bases` rewrote whole CRLF files as LF and replaced invalid bytes, because `read_note` normalizes text. Fix: work on the exact bytes, keep the file's newline style, skip files that are not valid UTF-8 (`skipped (not valid UTF-8)`), and report a dashboard symlinked outside the vault as `error` instead of a traceback.
  - S2: the spec said `--json --md`. Checked with Defuddle 0.19.13: `--json` alone fills `contentMarkdown` (80,338 chars on martinfowler.com), while `--json --md` leaves it empty and puts Markdown in `content`. S2 now says `--json`; the code was already right.
  - Hardening from non-blocking findings: multicast and NAT64-wrapped private addresses refused; impossible `published` dates become none; a shorter inner code fence no longer closes an outer one.
  - RED observed for all 9 new tests, then GREEN. Recheck limited to the blocker, with the verifier's own probes: CRLF preserved, invalid-byte hub untouched. `uv run pytest`: 321 passed; ruff clean.
- **L8 (evidence, T2):** `WebPageService.extract` (web/service.py) fetches, extracts and stores the page synchronously; only a successful extraction creates a job, already `transcript_ready`. `extract_web_page` tool (tools/web_tools.py). `get_transcript` renders web blocks as plain Markdown, and video blocks are unchanged. The `fake_defuddle` test helper moved to tests/fakes.py.
  - RED observed: 6 integration tests in tests/integration/test_web_pages.py, plus 1 unit test (trailing spaces in blocks). GREEN: `uv run pytest`: 328 passed; ruff clean.
- **L9 (evidence, T3):** `ArticleService` writes `web-article` and `web-source` notes, branching on the job platform; `find_existing`, `track_rewrite`, graph relation targets, review-status edits and search exclusions accept the web types (`ARTICLE_NOTE_TYPES` / `SOURCE_NOTE_TYPES` in models.py). `save_article` is the main save tool; `save_video_article` is registered as an alias of the same function.
  - Design decision (parent, security): page text is untrusted, so the source note neutralizes content that could act inside the vault. A `dataviewjs` block would run if the Dataview plugin has JavaScript queries enabled.
  - RED observed: 7 tests in tests/integration/test_web_articles.py. GREEN: `uv run pytest`: 335 passed; ruff clean.
  - Differential check (base c13e196 against branch, scratch /tmp/tmp.Q3BrKmkZkn): one video job run through get_transcript, get_job_status, save_video_article and a repeat save. Structured outputs and all written files are byte-identical once random ids are normalized.
- **L10 (evidence, T5 + live check):** README (web section, install, tables, `upgrade-bases`, safety, limitations), skill v1.2, server instructions, guidelines (web section), package description. `uv run pytest`: 335 passed; ruff clean.
  - Defuddle 0.19.13 installed globally (`npm install -g defuddle@0.19.13`); `doctor`: `[OK] defuddle ... (0.19.13)`.
  - Live extraction with a temporary state db: Simon Willison (4,850 words, 150 blocks, tracking parameter removed), Anthropic (redirect to /research/…, 2,738 words), martinfowler.com (11,857 words). Real 404 gave `page_unavailable` "HTTP 404"; localhost gave `domain_not_allowed`; a YouTube URL gave `unsupported_content`. example.com failed with ConnectError, and curl fails the same way here (TLS error 35), so that is the network.
- **L11 (evidence, independent verifier on T2 + T3 + T5):** S1, S5, S6, S8 and S9 PASS; no video regression (item 3); S4 PARTIAL with two blockers in `_neutralize_markdown`.
  - B1: a `dataviewjs` fence inside a list, quote or callout kept its language.
  - B2: a backtick fence with a backtick in its info string is a paragraph for Obsidian, but the code treated it as code, so `[[…]]`, `<iframe>` and `%%` slipped through. Advisories: Templater `<%` and Dataview inline JS `` `$=` `` passed unchanged.
  - Fix: guessing code regions line by line cannot match Obsidian's parser (a list item's closing fence opened a phantom region in the first fix attempt), so the neutralizer no longer tracks code. Every line gets the same treatment: unsafe fence languages are rewritten in any container, and a zero-width space breaks `[[`, `%%`, `<%`, inline queries and active HTML tags. Cost: copying code containing `[[` or `%%` from the source note carries an invisible character. The agent reads the raw text from the job, so articles are unaffected.
  - RED observed for the new container test, then GREEN. Recheck limited to the blockers, with the verifier's inputs: all 10 probes clean. `uv run pytest`: 336 passed; ruff clean.
  - Advisories also fixed: tool hints and README now name `save_article`. Left as a follow-up: `get_media_metadata` on a web job returns empty fields instead of an error.
- **L12 (2026-12-10, evidence, real-vault dry run):** `Dashboards/Video Library.base` was reported "skipped (customized)". Evidence: its filter reads `    - type == "video-article"` with no quotes, and no template in git history ever had that form (`git log -S` finds nothing). Obsidian rewrote the Base when it saved it and dropped the optional YAML quotes. Fix: `upgrade-bases` also recognizes the unquoted old and new filters, and counts only whole lines at the top-level indentation, so a nested view filter no longer counts as the generated one. RED observed for three new tests on the base code, then GREEN. `uv run pytest`: 339 passed; ruff clean. Dry run now: would upgrade 4 of 4 files, vault unchanged. The real upgrade still waits for the user's approval (S7).
- **L13 (2026-12-10, evidence, independent verifier on the L12 fix):** checks 1, 2, 4 and 5 PASS (CRLF and other bytes preserved, quoted and unquoted forms, topic hubs, suite and lint). Check 3 FAIL: the same old filter on two adjacent lines was half-upgraded, because counting substrings missed the shared newline. Fix: count whole lines. RED observed for the new adjacent-duplicate test (quoted and unquoted), then GREEN. Recheck with the verifier's probes: adjacent and non-adjacent duplicates are skipped as customized; an old line at the end of a file without a trailing newline now upgrades cleanly. `uv run pytest`: 341 passed; ruff clean.
- **L14 (2026-12-10, user, verbatim, on running the real upgrade):** "yes". `upgrade-bases` on the vault: upgraded 4 of 4 (`Dashboards/Video Library.base` and three topic hubs). Diffs show only the type filter line changed in each file; a follow-up dry run reports 0 to upgrade.
- **L15 (2026-12-10, user, verbatim):** "Run a subagent hydrogen so it reviews the code. Give it a little context of the goal" — then: "Check what the subagent returned to check if it is true and fix the ones u think u should fix". Gemini 4 Hydrogen reviewed `c13e196..HEAD`; each finding was checked against the code before fixing.
  - F1 (true, fixed): the fetcher's client honored `HTTP(S)_PROXY`; a proxy resolves names itself, past the public-address check. Now `trust_env=False`. (httpx2 ignores proxy variables when a transport is injected, so the test spies on the client arguments.)
  - F2 (true, fixed): `youtube。com` passed the video-domain check and httpx2 then fetched youtube.com; full-width `ｌｏｃａｌｈｏｓｔ` crashed with an uncaught `InvalidURL`. Hosts are now checked in the ASCII form httpx2 connects to (`raw_host`, not Python's IDNA 2003 codec, which maps `ß.de` to a different domain); unusable hosts are `invalid_url`, also on redirects.
  - F3 (true, fixed): `[[[x]]]`, `%%%` and `<<%%` left an active pair; every pair is now broken, runs included.
  - F4 (true, fixed): page `language` went raw into the source callout (a newline broke out of it), and page title, author and site name only got basic escaping. Language is kept only when it looks like a language tag; web metadata also gets the full neutralizer. Video transcripts are unchanged.
  - F5 (true, fixed): `split_blocks` treated `` ```python `x` `` as a fence and merged the rest of the page into one block.
  - F6 (partly): tests added for every fix above. Not added: an `existing_article` case in `extract_web_page` (reuse is already covered) and a failed-job case (web jobs are only created after a successful extraction).
  - Not fixed: an overall fetch deadline against slow-drip servers (each read still has its own timeout and the page size is capped).
  - RED: 10 new tests fail on the old code; GREEN: `uv run pytest`: 351 passed; ruff clean.
