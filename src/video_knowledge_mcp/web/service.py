"""Web pages as jobs: fetch, extract and store the page text like a transcript.

A web job is synchronous: the page is fetched and extracted inside the tool
call, and only a successful extraction creates a job, already
``transcript_ready``. It reuses the job and transcript tables with
``platform="web"`` and ``video_id=<page id>``, so the article half of the
pipeline (save, relations, topics, concepts) works unchanged.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import stat
import uuid
from pathlib import Path
from urllib.parse import unquote, urlsplit

from ..errors import ErrorCode, Stage, VideoKnowledgeError
from ..jobs.manager import idempotency_key
from ..jobs.repository import JobRecord, Repository, now_iso
from ..models import JobStatus, TranscriptResult, TranscriptSegment, WebMetadata
from ..settings import Settings
from ..video.url_parser import parse_video_url
from .extractor import DefuddleExtractor, split_blocks
from .fetcher import PDF_TYPE, WebFetcher
from .pdf import ExtractedPdf, PdfExtractor
from .url import normalize_web_url, page_id_for
from .x_article import parse_article

WEB_PLATFORM = "web"
WEB_PROVIDER = "defuddle"
X_ARTICLE_PROVIDER = "fxtwitter"
PDF_PROVIDER = "pdftotext"


class WebPageService:
    def __init__(
        self,
        settings: Settings,
        repository: Repository,
        fetcher: WebFetcher,
        extractor: DefuddleExtractor,
        pdf_extractor: PdfExtractor | None = None,
    ) -> None:
        self._settings = settings
        self._repo = repository
        self._fetcher = fetcher
        self._extractor = extractor
        self._pdf = pdf_extractor or PdfExtractor(settings.web)
        self._page_locks: dict[str, asyncio.Lock] = {}

    def _require_enabled(self) -> None:
        if not self._settings.web.enabled:
            raise VideoKnowledgeError(
                ErrorCode.UNSUPPORTED_CONTENT,
                "Web articles are disabled in config.toml.",
                recovery="Set [web] enabled = true in config.toml and restart the server.",
                stage=Stage.CONFIGURATION,
            )

    def _page_lock(self, page_id: str) -> asyncio.Lock:
        return self._page_locks.setdefault(page_id, asyncio.Lock())

    async def extract(self, url: str, *, force: bool = False) -> tuple[JobRecord, bool]:
        """Fetch and extract ``url``. Returns ``(job, reused)``."""
        self._require_enabled()
        x_post = self._x_post(url)
        if x_post is not None:
            return await self._extract_x_article(x_post, force=force)
        requested = normalize_web_url(url, self._settings.extractor.allowed_domains)
        page = await self._fetcher.fetch(requested)
        page_id = page_id_for(page.final_url)
        async with self._page_lock(page_id):
            previous = self._repo.jobs_for_source(WEB_PLATFORM, page_id)
            if not force and (reusable := _reusable(previous)):
                return reusable, True
            host = urlsplit(page.final_url).hostname or ""
            if page.content_type == PDF_TYPE:
                name = unquote(urlsplit(page.final_url).path.rsplit("/", 1)[-1]) or host
                pdf = await self._pdf.extract(page.data, fallback_title=name)
                metadata = _pdf_metadata(pdf, page_id, page.final_url, page.requested_url, host)
                return self._store(metadata, pdf.blocks, PDF_PROVIDER, notes=pdf.notes), False

            extracted = await self._extractor.extract(page.html, page.final_url)
            blocks = split_blocks(extracted.markdown)
            if not blocks:
                raise VideoKnowledgeError(
                    ErrorCode.UNSUPPORTED_CONTENT,
                    "No article text was found on the page.",
                    recovery="The page may need JavaScript or a login; try another URL.",
                    stage=Stage.EXTRACTION,
                )
            metadata = WebMetadata(
                page_id=page_id,
                canonical_url=page.final_url,
                requested_url=page.requested_url,
                title=extracted.title or host,
                site_name=extracted.site_name,
                author=extracted.author,
                published_at=extracted.published_at,
                language=extracted.language,
                description=extracted.description,
                domain=extracted.domain or host,
                word_count=extracted.word_count,
            )
            return self._store(metadata, blocks, WEB_PROVIDER), False

    async def extract_file(self, path: str, *, force: bool = False) -> tuple[JobRecord, bool]:
        """Extract a local PDF inside ``[web] pdf_dirs``. Returns ``(job, reused)``.

        The job is keyed by the file content, so a moved or renamed copy is reused.
        """
        self._require_enabled()
        resolved = self._local_pdf(path)
        data, page_id = await asyncio.to_thread(
            _read_and_hash_pdf, resolved, self._settings.web.max_pdf_mb
        )
        async with self._page_lock(page_id):
            previous = self._repo.jobs_for_source(WEB_PLATFORM, page_id)
            if not force and (reusable := _reusable(previous)):
                return reusable, True
            pdf = await self._pdf.extract(data, fallback_title=resolved.stem)
            uri = resolved.as_uri()
            metadata = _pdf_metadata(pdf, page_id, uri, uri, "local file")
            return self._store(metadata, pdf.blocks, PDF_PROVIDER, notes=pdf.notes), False

    def _local_pdf(self, raw: str) -> Path:
        expanded = Path(raw.strip()).expanduser()
        if not expanded.is_absolute():
            raise _path_error(
                ErrorCode.VALIDATION_ERROR,
                f"'{raw}' is not an absolute path.",
                "Give the absolute path of the PDF (or one starting with ~).",
            )
        try:
            resolved = expanded.resolve()
        except (OSError, ValueError) as exc:  # NUL byte, symlink loop…
            raise _path_error(
                ErrorCode.VALIDATION_ERROR,
                f"'{raw}' is not a usable path ({exc}).",
                "Check the path.",
            ) from exc
        roots = [root.resolve() for root in self._settings.web.pdf_dirs]
        if not any(resolved.is_relative_to(root) for root in roots):
            raise _path_error(
                ErrorCode.PATH_REJECTED,
                f"'{resolved}' is outside the folders allowed for PDFs.",
                "Move the file into an allowed folder or add its folder to [web] pdf_dirs "
                "in config.toml (allowed: " + ", ".join(str(r) for r in roots) + ").",
            )
        if not resolved.exists():
            raise _path_error(
                ErrorCode.VALIDATION_ERROR,
                f"File not found: '{resolved}'.",
                "Check the path.",
            )
        if not resolved.is_file():
            raise _path_error(
                ErrorCode.VALIDATION_ERROR,
                f"'{resolved}' is not a file.",
                "Give the path of a PDF file.",
            )
        return resolved

    def _x_post(self, url: str) -> str | None:
        """The canonical status URL of an X post, or None for any other URL."""
        try:
            ref = parse_video_url(url, self._settings.extractor.allowed_domains)
        except VideoKnowledgeError:
            parts = urlsplit((url or "").strip().strip("<>"))
            host = (parts.hostname or "").lower().rstrip(".")
            is_x_host = host in ("x.com", "twitter.com") or host.endswith(
                (".x.com", ".twitter.com")
            )
            if is_x_host and "/i/article/" in parts.path.lower():
                raise VideoKnowledgeError(
                    ErrorCode.UNSUPPORTED_CONTENT,
                    "This is the link of an X Article, which cannot be read directly.",
                    recovery=(
                        "Paste the URL of the X post that shares it (x.com/<user>/status/<id>)."
                    ),
                    stage=Stage.INPUT,
                ) from None
            return None
        return ref.canonical_url if ref.platform == "x" else None

    async def _extract_x_article(self, post_url: str, *, force: bool) -> tuple[JobRecord, bool]:
        api = self._settings.web.x_article_api.rstrip("/") + urlsplit(post_url).path
        article = parse_article(await self._fetcher.fetch_json(api))
        if article is None:
            raise VideoKnowledgeError(
                ErrorCode.UNSUPPORTED_CONTENT,
                "This X post is not an article (long-form text).",
                recovery="For a video post use inspect_video and start_transcription.",
                stage=Stage.EXTRACTION,
            )
        canonical = article.canonical_url or post_url
        page_id = page_id_for(canonical)
        async with self._page_lock(page_id):
            previous = self._repo.jobs_for_source(WEB_PLATFORM, page_id)
            if not force and (reusable := _reusable(previous)):
                return reusable, True
            blocks = split_blocks(article.markdown)
            if not blocks:
                raise VideoKnowledgeError(
                    ErrorCode.UNSUPPORTED_CONTENT,
                    "The X article has no text.",
                    recovery="Open the post in a browser to check it.",
                    stage=Stage.EXTRACTION,
                )
            metadata = WebMetadata(
                page_id=page_id,
                canonical_url=canonical,
                requested_url=post_url,
                title=article.title,
                site_name="X",
                author=article.author,
                published_at=article.published_at,
                language=article.language,
                description=article.description,
                domain="x.com",
                word_count=len(article.markdown.split()),
            )
            return self._store(metadata, blocks, X_ARTICLE_PROVIDER), False

    def _store(
        self,
        metadata: WebMetadata,
        blocks: list[str],
        provider: str,
        *,
        notes: list[str] | None = None,
    ) -> JobRecord:
        """Create a job that is already transcript_ready, holding the page text."""
        page_id = metadata.page_id
        revision = len(self._repo.jobs_for_source(WEB_PLATFORM, page_id))
        result = TranscriptResult(
            segments=[TranscriptSegment(start=0, text=block) for block in blocks],
            language=metadata.language,
            method="extraction",
            provider=provider,
            source_format="markdown",
            notes=list(notes or ()),
        )
        timestamp = now_iso()
        record = JobRecord(
            job_id=uuid.uuid4().hex[:12],
            # The revision keeps keys unique when a page is extracted again.
            idempotency_key=idempotency_key(
                WEB_PLATFORM, page_id, self._settings.vault.path, revision
            ),
            platform=WEB_PLATFORM,
            video_id=page_id,
            canonical_url=metadata.canonical_url,
            title=metadata.title,
            status=JobStatus.CREATED,
            progress=0.5,
            stage_message="Storing page text",
            language=metadata.language,
            provider=provider,
            metadata=metadata.model_dump(mode="json"),
            created_at=timestamp,
            updated_at=timestamp,
        )
        self._repo.create_job(record)
        try:
            text_hash = self._repo.save_transcript(record.job_id, WEB_PLATFORM, page_id, result)
        except Exception:
            self._repo.update_job(
                record.job_id,
                status=JobStatus.FAILED,
                error={"code": ErrorCode.INTERNAL_ERROR.value, "message": "Storing failed."},
                stage_message="Failed at internal",
            )
            raise
        ready = self._repo.update_job(
            record.job_id,
            status=JobStatus.TRANSCRIPT_READY,
            progress=1.0,
            stage_message="Page text ready",
            result={
                "text_hash": text_hash,
                "segments": len(result.segments),
                "characters": len(result.text),
                "language": result.language,
                "method": result.method,
                "captions_kind": None,
                "speakers": 0,
            },
        )
        return ready


def _path_error(code: ErrorCode, message: str, recovery: str) -> VideoKnowledgeError:
    return VideoKnowledgeError(code, message, recovery=recovery, stage=Stage.INPUT)


def _read_and_hash_pdf(path: Path, max_mb: int) -> tuple[bytes, str]:
    data = _read_pdf(path, max_mb)
    return data, hashlib.sha256(data).hexdigest()[:16]


def _read_pdf(path: Path, max_mb: int) -> bytes:
    limit = max_mb * 1024 * 1024
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise _path_error(
            ErrorCode.VALIDATION_ERROR,
            f"'{path.name}' cannot be read ({exc.strerror or exc}).",
            "Check the file permissions.",
        ) from exc
    try:
        with os.fdopen(fd, "rb") as handle:
            st = os.fstat(handle.fileno())
            if not stat.S_ISREG(st.st_mode):
                raise _path_error(
                    ErrorCode.VALIDATION_ERROR,
                    f"'{path}' is not a regular file.",
                    "Give the path of a PDF file.",
                )
            if st.st_size > limit:
                raise VideoKnowledgeError(
                    ErrorCode.LIMIT_EXCEEDED,
                    f"The PDF is larger than {max_mb} MB.",
                    recovery="Raise [web] max_pdf_mb if it is legitimate.",
                    stage=Stage.INPUT,
                )
            data = handle.read(limit + 1)
    except VideoKnowledgeError:
        raise
    except OSError as exc:
        raise _path_error(
            ErrorCode.VALIDATION_ERROR,
            f"'{path.name}' cannot be read ({exc.strerror or exc}).",
            "Check the file permissions.",
        ) from exc
    if len(data) > limit:
        raise VideoKnowledgeError(
            ErrorCode.LIMIT_EXCEEDED,
            f"The PDF is larger than {max_mb} MB.",
            recovery="Raise [web] max_pdf_mb if it is legitimate.",
            stage=Stage.INPUT,
        )
    if b"%PDF-" not in data[:1024]:
        raise VideoKnowledgeError(
            ErrorCode.UNSUPPORTED_CONTENT,
            f"'{path.name}' is not a PDF.",
            recovery="Only PDF files are supported.",
            stage=Stage.INPUT,
        )
    return data


def _pdf_metadata(
    pdf: ExtractedPdf, page_id: str, canonical: str, requested: str, domain: str
) -> WebMetadata:
    return WebMetadata(
        page_id=page_id,
        canonical_url=canonical,
        requested_url=requested,
        title=pdf.title,
        site_name=None,
        author=pdf.author,
        published_at=pdf.published_at,
        language=None,
        description=None,
        domain=domain,
        word_count=pdf.word_count,
    )


def _reusable(jobs: list[JobRecord]) -> JobRecord | None:
    return next((job for job in jobs if job.status != JobStatus.FAILED), None)
