# Prepare article: everything the writer needs in one call

Objective: cut the tool calls before writing an article. `prepare_article(job_id)` returns the job state, writing profile, existing article, guidelines, the first page of the text and the related-note candidates that today take 4–6 separate calls.
Branch: `feat/prepare-article`. Delivery: `ask-on-risk`. Test runner: `uv run pytest`.

## Specs

- **S1** — "Sigue con las mejoras". Next improvement is item 2 of the 2026-12-10 list: "A `prepare_article` tool. It would hand over the text, writing guidelines and related notes in one call instead of 5–6, so each article is faster and cheaper."
- **S2** — Design (parent decision): `prepare_article(job_id, include_guidelines=True)` returns `job_id`, `source_id`, `platform`, `url`, `title`, `creator` (author for web pages), `published_at`, `language`, `writing_profile`, `existing_article`, `guidelines` (null when `include_guidelines=false`), `transcript` (the same first page `get_transcript` returns), `related_candidates` (ranked from the source title, description and the start of the text; the source's own article and source note are left out), `existing_topics`, `concept_folders` and `next_step`. A job without a stored text fails with `job_not_ready`, like `get_transcript`.
- **S3** — The old tools keep working unchanged. Server instructions, both skills where relevant and the README use `prepare_article` as the default path.

- **S4** — Next improvement, item 3 of the list: "Batch mode. You would paste several URLs at once and get one article per URL." Design (parent decision): `start_batch(urls, strategy=None)`, at most 10 URLs, duplicates dropped, order kept. Per URL: video → background job (an X post is tried as an article first and falls back to the video path); web page → extracted right away; a source with an article → `existing` with its paths; any failure → `error` with code, message and recovery, without stopping the others. Returns `items`, `counts` (`started`, `existing`, `error`) and `next_step` (write one article at a time).

## Tasks

| ID | Specs | Route | Status | Commit |
|----|-------|-------|--------|--------|
| T1 | S2, S3 | inline (one unit; Risk: none, a new read-only tool) | done | 0a29817 |
| T2 | S4 | inline (one unit; Risk: none, reuses the existing job and page starters) | done | feat(batch) commit |

## Log

- **L1 (2026-12-10, user, verbatim):** "Sigue con las mejoras"
- **L2 (evidence, T1):** `tools/prepare_tools.py` reuses `transcript_for`, `_page`, `writing_profile`, `article_guidelines`, `search.related` and `existing_topics`; no existing tool changed. Server instructions, video-knowledge skill v1.4 and README use it as the default path. RED observed for 5 integration tests, then GREEN. Live read-only run on job 02c2bcff3a15: whole text in one page (246 blocks), deep tier, existing article reported; the live run showed the article listed as its own candidate, so the source's article and source note are now excluded (test added first). `uv run pytest`: 372 passed; ruff clean.
- **L3 (evidence, T2):** `batch.py` and `tools/batch_tools.py` reuse `jobs.start`, `web.extract` and `find_existing_article`. RED observed for 2 integration tests (mixed batch with a video, a page, an X Article, an invalid URL, a missing page and a duplicate; an existing article reported, not restarted), then GREEN. README section, tools table, server instructions and skill gate updated. `uv run pytest`: 374 passed; ruff clean.
