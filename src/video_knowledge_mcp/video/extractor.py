"""yt-dlp adapter: metadata, captions and audio, through argv-only subprocesses."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from ..errors import ErrorCode, Stage, VideoKnowledgeError
from ..models import CaptionTrack, VideoMetadata, VideoRef
from ..procs import CommandResult, run_command
from ..settings import Settings
from .metadata import normalize_metadata, preferred_format
from .url_parser import is_allowed_host

logger = logging.getLogger(__name__)

_UPDATE_HINT = "update yt-dlp (e.g. `pip install -U yt-dlp` or your package manager)"
_MAX_FILESIZE_MARKER = "larger than max-filesize"

# yt-dlp extractors this server is willing to run. Restricting them prevents the
# generic extractor from following a URL to an arbitrary host (SSRF).
_EXTRACTORS = {"youtube": "youtube", "x": "twitter"}
_EXPECTED_EXTRACTOR_KEYS = {"youtube": {"Youtube"}, "x": {"Twitter"}}

_UNAVAILABLE_MARKERS = (
    "video unavailable",
    "private video",
    "this video is private",
    "has been removed",
    "account associated with this video has been terminated",
    "members-only",
    "join this channel",
    "sign in to confirm your age",
    "this video is not available",
    "no video could be found in this tweet",
    "no video formats found",
    "requested content is not available",
    "suspended",
    "protected",
    "http error 404",
    "drm",
)


class YtDlpExtractor:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._cfg = settings.extractor

    # ------------------------------------------------------------------ args
    def base_args(self, ref: VideoRef) -> list[str]:
        cache_dir = self._settings.storage.temp_dir / "yt-dlp-cache"
        args = [
            self._cfg.binary,
            "--ignore-config",
            "--no-playlist",
            "--no-progress",
            "--no-color",
            "--socket-timeout",
            str(self._cfg.socket_timeout_seconds),
            "--retries",
            "3",
            "--extractor-retries",
            "2",
            "--use-extractors",
            _EXTRACTORS[ref.platform],
            "--cache-dir",
            str(cache_dir),
        ]
        for runtime in self._cfg.js_runtimes:
            args += ["--js-runtimes", runtime]
        if self._cfg.cookies_from_browser != "none":
            args += ["--cookies-from-browser", self._cfg.cookies_from_browser]
        return args

    # -------------------------------------------------------------- metadata
    async def fetch_info(self, ref: VideoRef) -> dict[str, Any]:
        argv = [
            *self.base_args(ref),
            "--skip-download",
            "--dump-single-json",
            "--",
            ref.canonical_url,
        ]
        result = await run_command(
            argv, timeout=self._settings.app.metadata_timeout_seconds, stage=Stage.EXTRACTION
        )
        if result.returncode != 0:
            raise self._classify_failure(result, "metadata")
        try:
            info = json.loads(result.stdout_text)
        except json.JSONDecodeError as exc:
            raise VideoKnowledgeError(
                ErrorCode.EXTRACTION_FAILED,
                "yt-dlp returned invalid metadata.",
                recovery=f"{_UPDATE_HINT.capitalize()} and retry.",
                stage=Stage.EXTRACTION,
                retryable=True,
            ) from exc
        info = self._unwrap_playlist(info)
        self._validate_info(info, ref)
        return info

    async def fetch_metadata(self, ref: VideoRef) -> VideoMetadata:
        return normalize_metadata(await self.fetch_info(ref), ref)

    def check_limits(self, metadata: VideoMetadata) -> None:
        if metadata.live_status in {"is_live", "is_upcoming", "post_live"}:
            raise VideoKnowledgeError(
                ErrorCode.UNSUPPORTED_CONTENT,
                "Live or upcoming streams are not supported.",
                recovery="Retry once the stream has finished and been processed by the platform.",
                stage=Stage.ACCESS,
            )
        max_seconds = self._settings.app.max_video_duration_minutes * 60
        if metadata.duration_seconds and metadata.duration_seconds > max_seconds:
            raise VideoKnowledgeError(
                ErrorCode.LIMIT_EXCEEDED,
                f"The video lasts {metadata.duration_seconds // 60} min; the limit is "
                f"{self._settings.app.max_video_duration_minutes} min.",
                recovery="Raise [app].max_video_duration_minutes if this is intended.",
                stage=Stage.INPUT,
            )

    # -------------------------------------------------------------- captions
    async def download_captions(self, ref: VideoRef, track: CaptionTrack, dest_dir: Path) -> Path:
        dest_dir.mkdir(parents=True, exist_ok=True)
        fmt = preferred_format(track)
        argv = [
            *self.base_args(ref),
            "--skip-download",
            "--write-auto-subs" if track.kind == "auto" else "--write-subs",
            "--sub-langs",
            track.language,
            "--sub-format",
            f"{fmt}/vtt/srt/best",
            "-o",
            str(dest_dir / "captions.%(ext)s"),
            "--",
            ref.canonical_url,
        ]
        result = await run_command(
            argv, timeout=self._settings.app.metadata_timeout_seconds, stage=Stage.EXTRACTION
        )
        if result.returncode != 0:
            raise self._classify_failure(result, "captions")
        files = sorted(
            p
            for p in dest_dir.glob("captions.*")
            if p.suffix.lstrip(".") in {"json3", "vtt", "srt"}
        )
        if not files:
            raise VideoKnowledgeError(
                ErrorCode.NO_CAPTIONS,
                f"yt-dlp did not produce a caption file for '{track.language}'.",
                recovery="Retry with strategy 'provider' or 'local' to transcribe the audio.",
                stage=Stage.EXTRACTION,
            )
        return files[0]

    # ----------------------------------------------------------------- audio
    async def download_audio(self, ref: VideoRef, dest_dir: Path) -> Path:
        dest_dir.mkdir(parents=True, exist_ok=True)
        argv = [
            *self.base_args(ref),
            "-f",
            "bestaudio/best[height<=480]/best",
            "--max-filesize",
            f"{self._settings.app.max_download_size_mb}M",
            "--no-part",
            "--no-mtime",
            "--print",
            "after_move:filepath",
            "-o",
            str(dest_dir / "source.%(ext)s"),
            "--",
            ref.canonical_url,
        ]
        result = await run_command(
            argv, timeout=self._settings.app.job_timeout_seconds, stage=Stage.EXTRACTION
        )
        if result.returncode != 0:
            raise self._classify_failure(result, "audio")
        # With --max-filesize yt-dlp skips the download and still exits 0.
        if _MAX_FILESIZE_MARKER in f"{result.stdout_text}\n{result.stderr_text}".lower():
            raise self._size_limit_error()
        printed = [line.strip() for line in result.stdout_text.splitlines() if line.strip()]
        candidate = Path(printed[-1]) if printed else None
        if candidate is None or not candidate.is_file():
            candidates = sorted(dest_dir.glob("source.*"))
            candidate = candidates[0] if candidates else None
        if candidate is None:
            raise VideoKnowledgeError(
                ErrorCode.EXTRACTION_FAILED,
                "yt-dlp finished without producing an audio file (the size limit may have "
                "been reached).",
                recovery="Raise [app].max_download_size_mb or check the video.",
                stage=Stage.EXTRACTION,
            )
        if dest_dir.resolve() not in candidate.resolve().parents:
            raise VideoKnowledgeError(
                ErrorCode.EXTRACTION_FAILED,
                "yt-dlp wrote outside the job directory.",
                stage=Stage.EXTRACTION,
            )
        return candidate

    # --------------------------------------------------------------- helpers
    @staticmethod
    def _unwrap_playlist(info: dict[str, Any]) -> dict[str, Any]:
        if info.get("_type") == "playlist":
            entries = [e for e in (info.get("entries") or []) if isinstance(e, dict)]
            if not entries:
                raise VideoKnowledgeError(
                    ErrorCode.UNSUPPORTED_CONTENT,
                    "The post does not contain a downloadable video.",
                    stage=Stage.ACCESS,
                )
            first = dict(entries[0])
            for key in ("title", "uploader", "channel", "upload_date", "description"):
                first.setdefault(key, info.get(key))
            return first
        return info

    def _validate_info(self, info: dict[str, Any], ref: VideoRef) -> None:
        key = str(info.get("extractor_key") or "")
        if key not in _EXPECTED_EXTRACTOR_KEYS[ref.platform]:
            raise VideoKnowledgeError(
                ErrorCode.UNSUPPORTED_CONTENT,
                f"Unexpected extractor '{key}' for a {ref.platform} URL.",
                stage=Stage.ACCESS,
            )
        page = str(info.get("webpage_url") or "")
        host = urlsplit(page).hostname or ""
        if page and not is_allowed_host(host, self._cfg.allowed_domains):
            raise VideoKnowledgeError(
                ErrorCode.DOMAIN_NOT_ALLOWED,
                f"The video resolved to a non-allowed host '{host}'.",
                stage=Stage.ACCESS,
            )
        if ref.platform == "youtube" and str(info.get("id")) != ref.video_id:
            raise VideoKnowledgeError(
                ErrorCode.EXTRACTION_FAILED,
                "yt-dlp returned metadata for a different video.",
                stage=Stage.EXTRACTION,
            )

    @staticmethod
    def _size_limit_error() -> VideoKnowledgeError:
        return VideoKnowledgeError(
            ErrorCode.LIMIT_EXCEEDED,
            "The media exceeds the configured download size limit.",
            recovery="Raise [app].max_download_size_mb if this is intended.",
            stage=Stage.EXTRACTION,
        )

    @staticmethod
    def _classify_failure(result: CommandResult, what: str) -> VideoKnowledgeError:
        tail = result.stderr_tail()
        lowered = tail.lower()
        # Only the error lines are useful (and safe) to surface.
        reason = next(
            (
                line.split("ERROR:", 1)[1].strip()
                for line in reversed(tail.splitlines())
                if "ERROR:" in line
            ),
            tail.splitlines()[-1] if tail else "unknown error",
        )
        reason = reason[:300]
        if "/i/article/" in lowered:
            return VideoKnowledgeError(
                ErrorCode.UNSUPPORTED_CONTENT,
                "This X post is an article (long-form text), not a video.",
                recovery="Use extract_web_page with the post URL to turn it into an article.",
                stage=Stage.ACCESS,
            )
        if "unsupported url" in lowered:
            return VideoKnowledgeError(
                ErrorCode.UNSUPPORTED_CONTENT,
                f"yt-dlp does not support this URL: {reason}",
                stage=Stage.ACCESS,
            )
        if any(marker in lowered for marker in _UNAVAILABLE_MARKERS):
            return VideoKnowledgeError(
                ErrorCode.VIDEO_UNAVAILABLE,
                f"The video is not accessible ({what}): {reason}",
                recovery="Check that the video is public. For content you can legitimately "
                'access in Firefox, set [extractor].cookies_from_browser = "firefox".',
                stage=Stage.ACCESS,
            )
        if _MAX_FILESIZE_MARKER in lowered:
            return YtDlpExtractor._size_limit_error()
        return VideoKnowledgeError(
            ErrorCode.EXTRACTION_FAILED,
            f"yt-dlp failed while fetching {what}: {reason}",
            recovery=f"Retry; if it keeps failing, {_UPDATE_HINT}.",
            stage=Stage.EXTRACTION,
            retryable=True,
        )
