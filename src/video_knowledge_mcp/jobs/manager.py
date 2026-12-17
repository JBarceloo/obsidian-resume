"""Background transcription jobs with persistent state and idempotency."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import shutil
import time
import uuid
from pathlib import Path

from .. import PIPELINE_VERSION
from ..errors import ErrorCode, Stage, VideoKnowledgeError
from ..models import JobStatus, TranscriptResult, VideoRef
from ..settings import Settings, TranscriptionStrategy
from ..transcription.base import MediaAsset
from ..transcription.factory import ProviderRegistry, plan_providers
from ..video.extractor import YtDlpExtractor
from ..video.media import MediaProcessor
from ..video.url_parser import parse_video_url
from .repository import JobRecord, Repository, now_iso

logger = logging.getLogger(__name__)

# Errors that make every other provider pointless (the video itself is the problem).
_FATAL_CODES = {
    ErrorCode.VIDEO_UNAVAILABLE,
    ErrorCode.UNSUPPORTED_CONTENT,
    ErrorCode.LIMIT_EXCEEDED,
    ErrorCode.DOMAIN_NOT_ALLOWED,
}
_MIN_TRANSCRIPT_CHARS = 20


def idempotency_key(platform: str, video_id: str, vault: Path | None, revision: int = 0) -> str:
    raw = (
        f"{platform}:{video_id}|{vault.resolve() if vault else ''}|v{PIPELINE_VERSION}|r{revision}"
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class JobManager:
    def __init__(
        self,
        settings: Settings,
        repository: Repository,
        extractor: YtDlpExtractor,
        media: MediaProcessor,
        registry: ProviderRegistry,
    ) -> None:
        self._settings = settings
        self._repo = repository
        self._extractor = extractor
        self._media = media
        self._registry = registry
        self._semaphore = asyncio.Semaphore(settings.app.max_job_concurrency)
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._events: dict[str, asyncio.Event] = {}

    @property
    def jobs_dir(self) -> Path:
        return self._settings.storage.temp_dir / "jobs"

    # ------------------------------------------------------------ lifecycle
    def startup(self) -> None:
        interrupted = self._repo.mark_interrupted()
        if interrupted:
            logger.info("marked %d interrupted job(s) as failed", len(interrupted))
        purged = self._repo.purge_failed(self._settings.storage.keep_failed_jobs_days)
        if purged:
            logger.info("purged %d old failed job(s)", purged)
        self.cleanup_temp()

    async def shutdown(self) -> None:
        for task in list(self._tasks.values()):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks.values(), return_exceptions=True)

    def cleanup_temp(self) -> int:
        """Remove job work dirs that no running job owns and are past retention."""
        if not self.jobs_dir.is_dir():
            return 0
        keep_seconds = self._settings.storage.keep_audio_days * 86400
        active = set(self._tasks) | self._repo.active_job_ids()
        removed = 0
        for path in self.jobs_dir.iterdir():
            if not path.is_dir() or path.name in active:
                continue
            try:
                age = time.time() - path.stat().st_mtime
            except FileNotFoundError:
                continue
            if age >= keep_seconds:
                shutil.rmtree(path, ignore_errors=True)
                removed += 1
        return removed

    # ---------------------------------------------------------------- start
    async def start(
        self,
        url: str,
        *,
        strategy: TranscriptionStrategy | None = None,
        language: str | None = None,
        force: bool = False,
    ) -> tuple[JobRecord, bool]:
        """Create (or reuse) a job. Returns ``(job, reused)``."""
        ref = parse_video_url(url, self._settings.extractor.allowed_domains)
        vault = self._settings.vault.path
        revision = 0
        if force:
            revision = len(self._repo.jobs_for_source(ref.platform, ref.video_id))
        key = idempotency_key(ref.platform, ref.video_id, vault, revision)
        if not force:
            existing = self._repo.find_reusable_job(key)
            if existing:
                return existing, True
        timestamp = now_iso()
        record = JobRecord(
            job_id=uuid.uuid4().hex[:12],
            idempotency_key=key,
            platform=ref.platform,
            video_id=ref.video_id,
            canonical_url=ref.canonical_url,
            status=JobStatus.CREATED,
            strategy=strategy or self._settings.transcription.strategy,
            language=language,
            created_at=timestamp,
            updated_at=timestamp,
        )
        self._repo.create_job(record)
        self._events[record.job_id] = asyncio.Event()
        task = asyncio.create_task(self._run(record.job_id, ref, record.strategy, language))  # type: ignore[arg-type]
        self._tasks[record.job_id] = task
        task.add_done_callback(lambda _t, job_id=record.job_id: self._tasks.pop(job_id, None))
        return record, False

    def _latest_reusable(self, ref: VideoRef) -> JobRecord | None:
        for job in self._repo.jobs_for_source(ref.platform, ref.video_id):
            if job.status != JobStatus.FAILED:
                return job
        return None

    # ---------------------------------------------------------------- query
    def get(self, job_id: str) -> JobRecord:
        record = self._repo.get_job(job_id)
        if record is None:
            raise VideoKnowledgeError(
                ErrorCode.JOB_NOT_FOUND,
                f"No job with id '{job_id}'.",
                recovery="Call start_transcription with the video URL.",
                stage=Stage.INPUT,
            )
        return record

    def jobs_for_source(self, platform: str, video_id: str) -> list[JobRecord]:
        """Jobs for one video, newest first."""
        return self._repo.jobs_for_source(platform, video_id)

    async def wait(self, job_id: str, seconds: float) -> JobRecord:
        record = self.get(job_id)
        deadline = time.monotonic() + max(0.0, min(seconds, self._settings.app.max_wait_seconds))
        while not (record.status.is_terminal or record.status.has_transcript):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            event = self._events.get(job_id)
            if event is None:
                # Job owned by another server process: poll the shared database.
                await asyncio.sleep(min(1.0, remaining))
            else:
                try:
                    await asyncio.wait_for(event.wait(), timeout=remaining)
                except TimeoutError:
                    break
            record = self.get(job_id)
        return self.get(job_id)

    def transcript_for(
        self, job_id: str | None, source_id: str | None
    ) -> tuple[JobRecord, TranscriptResult, str]:
        if not job_id and source_id:
            platform, _, video = source_id.rpartition(":")
            job_id = self._repo.latest_transcript_job(platform or None, video)
            if job_id is None:
                raise VideoKnowledgeError(
                    ErrorCode.TRANSCRIPT_NOT_FOUND,
                    f"No stored transcript for source '{source_id}'.",
                    recovery="Call start_transcription first.",
                    stage=Stage.INPUT,
                )
        if not job_id:
            raise VideoKnowledgeError(
                ErrorCode.VALIDATION_ERROR, "Provide job_id or source_id.", stage=Stage.INPUT
            )
        record = self.get(job_id)
        stored = self._repo.get_transcript(job_id)
        if stored is None:
            raise VideoKnowledgeError(
                ErrorCode.JOB_NOT_READY,
                f"The job is '{record.status.value}', the transcript is not ready yet.",
                recovery="Poll get_job_status(job_id, wait_seconds=25).",
                stage=Stage.TRANSCRIPTION,
                retryable=record.status != JobStatus.FAILED,
            )
        result, text_hash = stored
        return record, result, text_hash

    def record_result(self, job_id: str, result: dict[str, object]) -> JobRecord:
        """Replace the job's result payload without changing its status."""
        return self._repo.update_job(job_id, result=result)

    def mark(self, job_id: str, status: JobStatus, **fields: object) -> JobRecord:
        record = self._repo.update_job(job_id, status=status, **fields)
        self._notify(job_id)
        return record

    # ------------------------------------------------------------------ run
    def _notify(self, job_id: str) -> None:
        event = self._events.get(job_id)
        if event is not None:
            event.set()
            self._events[job_id] = asyncio.Event()

    def _update(
        self, job_id: str, status: JobStatus, progress: float, message: str, **fields: object
    ) -> None:
        self._repo.update_job(
            job_id, status=status, progress=progress, stage_message=message, **fields
        )
        self._notify(job_id)

    async def _run(
        self, job_id: str, ref: VideoRef, strategy: TranscriptionStrategy, language: str | None
    ) -> None:
        work_dir = self.jobs_dir / job_id
        attempts: list[dict[str, object]] = []
        try:
            async with self._semaphore, asyncio.timeout(self._settings.app.job_timeout_seconds):
                work_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
                await self._pipeline(job_id, ref, strategy, language, work_dir, attempts)
        except VideoKnowledgeError as exc:
            self._fail(job_id, exc, attempts)
        except TimeoutError:
            self._fail(
                job_id,
                VideoKnowledgeError(
                    ErrorCode.TIMEOUT,
                    f"The job exceeded {self._settings.app.job_timeout_seconds} s.",
                    recovery="Raise [app].job_timeout_seconds or use a faster provider.",
                    stage=Stage.TRANSCRIPTION,
                    retryable=True,
                ),
                attempts,
            )
        except asyncio.CancelledError:
            self._fail(
                job_id,
                VideoKnowledgeError(
                    ErrorCode.INTERNAL_ERROR,
                    "The job was cancelled (server shutdown).",
                    stage=Stage.INTERNAL,
                    retryable=True,
                ),
                attempts,
            )
            raise
        except Exception:
            logger.exception("job %s crashed", job_id)
            self._fail(
                job_id,
                VideoKnowledgeError(
                    ErrorCode.INTERNAL_ERROR,
                    "Unexpected internal error; see the server log.",
                    stage=Stage.INTERNAL,
                ),
                attempts,
            )
        finally:
            self._events.pop(job_id, None)
            if self._settings.storage.keep_audio_days == 0:
                shutil.rmtree(work_dir, ignore_errors=True)

    async def _pipeline(
        self,
        job_id: str,
        ref: VideoRef,
        strategy: TranscriptionStrategy,
        language: str | None,
        work_dir: Path,
        attempts: list[dict[str, object]],
    ) -> None:
        self._update(job_id, JobStatus.INSPECTING, 0.05, "Fetching metadata")
        metadata = await self._extractor.fetch_metadata(ref)
        self._extractor.check_limits(metadata)
        self._repo.update_job(
            job_id, title=metadata.title, metadata=metadata.model_dump(mode="json")
        )

        current_provider = ""

        async def load_audio() -> Path:
            self._update(job_id, JobStatus.DOWNLOADING_AUDIO, 0.2, "Downloading audio")
            path = await self._extractor.download_audio(ref, work_dir / "download")
            info = await self._media.probe(path)
            if metadata.duration_seconds is None and info.duration_seconds is not None:
                updated_meta = metadata.model_copy(
                    update={"duration_seconds": info.duration_seconds}
                )
                self._extractor.check_limits(updated_meta)
                asset.metadata = updated_meta
            self._repo.update_job(
                job_id,
                media={
                    "temp_path": str(path),
                    "duration_seconds": info.duration_seconds,
                    "codec": info.codec,
                    "sample_rate": info.sample_rate,
                    "channels": info.channels,
                    "size_bytes": info.size_bytes,
                    "kept": self._settings.storage.keep_audio_days > 0,
                },
            )
            # The audio is fetched lazily by the provider: report the transcription again,
            # or the job would say "downloading" for the whole (possibly long) run.
            self._update(
                job_id, JobStatus.TRANSCRIBING, 0.4, f"Transcribing with {current_provider}"
            )
            return path

        asset = MediaAsset(ref=ref, metadata=metadata, work_dir=work_dir, _audio_loader=load_audio)
        plan = plan_providers(self._settings, strategy)
        result: TranscriptResult | None = None
        for name in plan:
            provider = self._registry.get(name)
            status = provider.status()
            if not status.available:
                attempts.append({"provider": name, "outcome": "skipped", "reason": status.detail})
                continue
            current_provider = name
            if name == "captions":
                self._update(job_id, JobStatus.EXTRACTING_CAPTIONS, 0.15, "Fetching captions")
            else:
                self._update(job_id, JobStatus.TRANSCRIBING, 0.4, f"Transcribing with {name}")
            try:
                candidate = await provider.transcribe(
                    asset,
                    language=language,
                    include_timestamps=self._settings.transcription.save_timestamps,
                    include_speakers=self._settings.transcription.save_speakers,
                )
            except VideoKnowledgeError as exc:
                attempts.append(
                    {
                        "provider": name,
                        "outcome": "failed",
                        "code": exc.code.value,
                        "reason": exc.message,
                    }
                )
                if exc.code in _FATAL_CODES:
                    raise
                continue
            if sum(len(s.text) for s in candidate.segments) < _MIN_TRANSCRIPT_CHARS:
                attempts.append(
                    {"provider": name, "outcome": "failed", "reason": "empty transcript"}
                )
                continue
            attempts.append({"provider": name, "outcome": "succeeded"})
            result = candidate
            break

        if result is None:
            raise VideoKnowledgeError(
                ErrorCode.TRANSCRIPTION_FAILED,
                "No transcription method succeeded: "
                + "; ".join(f"{a['provider']}: {a.get('reason', a['outcome'])}" for a in attempts),
                recovery="Configure GEMINI_API_KEY or [providers.whisper_cpp] (run "
                "`video-knowledge-mcp doctor`), or try another strategy.",
                stage=Stage.TRANSCRIPTION,
                details={"attempts": attempts},
            )
        if not self._settings.transcription.save_speakers:
            result = result.model_copy(
                update={
                    "segments": [s.model_copy(update={"speaker": None}) for s in result.segments]
                }
            )
        text_hash = self._repo.save_transcript(job_id, ref.platform, ref.video_id, result)
        self._update(
            job_id,
            JobStatus.TRANSCRIPT_READY,
            1.0,
            "Transcript ready",
            provider=result.provider,
            attempts=attempts,
            result={
                "text_hash": text_hash,
                "segments": len(result.segments),
                "characters": len(result.text),
                "language": result.language,
                "method": result.method,
                "captions_kind": result.captions_kind,
                "speakers": len({seg.speaker for seg in result.segments if seg.speaker}),
            },
        )

    def _fail(
        self, job_id: str, error: VideoKnowledgeError, attempts: list[dict[str, object]]
    ) -> None:
        logger.info("job %s failed: %s", job_id, error)
        payload = error.to_dict()
        payload.pop("details", None)
        self._repo.update_job(
            job_id,
            status=JobStatus.FAILED,
            error=payload,
            attempts=attempts,
            stage_message=f"Failed at {error.stage.value}",
        )
        self._notify(job_id)
