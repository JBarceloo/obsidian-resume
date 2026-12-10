# PDF sources: PDF URLs and local PDF files become article jobs

Objective: turn a PDF (a link or a file on disk) into a ready job whose text is read like a page, so the article pipeline works unchanged.
Branch: `main` (user rule: work on main). Delivery: `ask-on-risk`. Test runner: `uv run pytest`.

## Specs

- **S1** — "Sigue con las mejoras: soporte para PDFs". Scope chosen by the user: "URLs y archivos (Recommended)": "Enlaces a PDFs y también rutas de archivos de tu disco (papers descargados, ebooks)."
- **S2** — Extraction (parent decision, stated in the question): text is extracted with `pdftotext` (and metadata with `pdfinfo`), optional external binaries like Defuddle, no new Python dependency. The PDF is passed on stdin. Text becomes blocks (paragraphs, hyphenated line breaks joined, page breaks as block breaks). A PDF without a text layer (scanned) fails with `unsupported_content` saying OCR is not supported. Missing binaries fail with `dependency_missing` and an install hint; `doctor` reports them. Settings under `[web]`: `pdftotext_binary`, `pdfinfo_binary`, `max_pdf_mb` (default 50), `max_pdf_pages` (default 500).
- **S3** — PDF URLs: `extract_web_page(url)` accepts a URL that serves `application/pdf` with the same address checks, redirects and deadline as a page; size limit `max_pdf_mb`. Provider `pdftotext`. Title from the PDF metadata, else the first text line, else the file name.
- **S4** — Local files: a new tool `extract_pdf_file(path)`. The path must resolve (after `~` and symlinks) inside one of `[web] pdf_dirs` (default `["~"]`), be a regular file, start with `%PDF-` and be at most `max_pdf_mb`. The job is identified by the file content (sha256), so the same file is reused even after moving it, unless `force=true`; the source URL is the `file://` URI of the file.
- **S5** — Docs: README, server instructions, video-knowledge skill, example config and CLI/tool help mention PDFs.

## Tasks

| ID | Specs | Route | Status | Commit |
|----|-------|-------|--------|--------|
| T1 | S2 | inline (core extractor + settings + doctor; Risk: none) | done | feat(pdf) extractor commit |
| T2 | S3 | inline (fetcher returns bytes for PDF; Risk: item 3 check — shared fetcher, existing page tests pin it) | done | feat(pdf) links commit |
| T3 | S4, S5 | inline (new tool; Risk: item 2 — reads local files, guarded by allowed dirs and %PDF- magic) | done (verified) | feat(pdf) local files commit |

## Log

- **L1 (2026-12-10, user, verbatim):** "Sigue con las mejoras: soporte para PDFs"
- **L2 (2026-12-10, user answer):** "URLs y archivos (Recommended)"
- **L3 (evidence):** `pdftotext 26.11.0` and `pdfinfo` read the PDF from stdin (`- -`); `pdfinfo -isodates` gives ISO dates. No CI in the repo; integration tests that need the binaries skip when they are missing.
- **L4 (evidence, T1):** `web/pdf.py` (`PdfExtractor`, `text_blocks`, `parse_pdfinfo`), settings `pdftotext_binary`, `pdfinfo_binary`, `max_pdf_mb`, `max_pdf_pages`, doctor `pdftotext` check. Tests written before the code (13 in `tests/unit/test_pdf.py` with a real generated PDF via `tests.fakes.make_pdf`, 2 doctor tests observed RED then GREEN). `uv run pytest`: 396 passed; ruff clean.
- **L5 (evidence, T2):** `WebFetcher.fetch` accepts `application/pdf`, `application/x-pdf` and `application/octet-stream` when the body has `%PDF-` in its first 1 KB, returns raw bytes (`FetchedPage.data`), with its own `max_pdf_mb` limit; `fetch_json` still refuses PDFs. `WebPageService` routes PDFs to `PdfExtractor` (provider `pdftotext`, title from metadata → first line → file name). RED observed (9 fetcher tests, 2 integration tests), then GREEN; existing HTML page tests unchanged and passing (only the refusal message changed to "not an HTML page or a PDF"). `uv run pytest`: 404 passed; ruff clean.
- **L6 (evidence, T3):** `WebPageService.extract_file` + tool `extract_pdf_file`; `[web] pdf_dirs` (default `["~"]`, expanded). Order of checks: absolute path → resolved inside `pdf_dirs` (before any existence check, so nothing outside leaks) → exists → regular file → read at most `max_pdf_mb`+1 bytes → `%PDF-` in the first 1 KB. Job id = sha256 of the content; URL = `file://` URI. RED observed (9 integration tests erroring/failing), then GREEN. Docs: README "PDFs" section and security notes, tools table, config example, server instructions, video-knowledge skill v1.5. `uv run pytest`: 413 passed; ruff clean. Risk item 2 (local file reads) → independent verifier.
- **L7 (verification, T1–T3):** independent verifier (sonnet): S1–S5 covered, no blockers; local guard held against `..`, file/dir symlinks out, prefix collision, FIFO and /dev/zero (no hang), 700 MB sparse file (limit hit in 0.02 s), no existence oracle outside `pdf_dirs`. Non-blocking: a NUL byte in the path and an unreadable file gave `internal_error`; fixed (both now `validation_error`, tests first, RED then GREEN). `uv run pytest`: 415 passed; ruff clean. Verifier scratch removed.
