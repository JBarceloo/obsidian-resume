"""Web pages as jobs: fetch, extract and store the page text like a transcript.

A web job is synchronous: the page is fetched and extracted inside the tool
call, and only a successful extraction creates a job, already
``transcript_ready``. It reuses the job and transcript tables with
``platform="web"`` and ``video_id=<page id>``, so the article half of the
pipeline (save, relations, topics, concepts) works unchanged.
"""

from __future__ import annotations

import uuid
from urllib.parse import urlsplit

from ..errors import ErrorCode, Stage, VideoKnowledgeError
from ..jobs.manager import idempotency_key
from ..jobs.repository import JobRecord, Repository, now_iso
from ..models import JobStatus, TranscriptResult, TranscriptSegment, WebMetadata
from ..settings import Settings
from .extractor import DefuddleExtractor, split_blocks
from .fetcher import WebFetcher
from .url import normalize_web_url, page_id_for

WEB_PLATFORM = "web"
WEB_PROVIDER = "defuddle"


class WebPageService:
    def __init__(
        self,
        settings: Settings,
        repository: Repository,
        fetcher: WebFetcher,
        extractor: DefuddleExtractor,
    ) -> None:
        self._settings = settings
        self._repo = repository
        self._fetcher = fetcher
        self._extractor = extractor

    async def extract(self, url: str, *, force: bool = False) -> tuple[JobRecord, bool]:
        """Fetch and extract ``url``. Returns ``(job, reused)``."""
        if not self._settings.web.enabled:
            raise VideoKnowledgeError(
                ErrorCode.UNSUPPORTED_CONTENT,
                "Web articles are disabled in config.toml.",
                recovery="Set [web] enabled = true in config.toml and restart the server.",
                stage=Stage.CONFIGURATION,
            )
        requested = normalize_web_url(url, self._settings.extractor.allowed_domains)
        page = await self._fetcher.fetch(requested)
        page_id = page_id_for(page.final_url)
        previous = self._repo.jobs_for_source(WEB_PLATFORM, page_id)
        if not force:
            for job in previous:
                if job.status != JobStatus.FAILED:
                    return job, True

        extracted = await self._extractor.extract(page.html, page.final_url)
        blocks = split_blocks(extracted.markdown)
        if not blocks:
            raise VideoKnowledgeError(
                ErrorCode.UNSUPPORTED_CONTENT,
                "No article text was found on the page.",
                recovery="The page may need JavaScript or a login; try another URL.",
                stage=Stage.EXTRACTION,
            )
        host = urlsplit(page.final_url).hostname or ""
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
        result = TranscriptResult(
            segments=[TranscriptSegment(start=0, text=block) for block in blocks],
            language=extracted.language,
            method="extraction",
            provider=WEB_PROVIDER,
            source_format="markdown",
        )
        timestamp = now_iso()
        record = JobRecord(
            job_id=uuid.uuid4().hex[:12],
            # The revision keeps keys unique when a page is extracted again.
            idempotency_key=idempotency_key(
                WEB_PLATFORM, page_id, self._settings.vault.path, len(previous)
            ),
            platform=WEB_PLATFORM,
            video_id=page_id,
            canonical_url=page.final_url,
            title=metadata.title,
            status=JobStatus.CREATED,
            progress=0.5,
            stage_message="Storing page text",
            language=extracted.language,
            provider=WEB_PROVIDER,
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
        return ready, False
