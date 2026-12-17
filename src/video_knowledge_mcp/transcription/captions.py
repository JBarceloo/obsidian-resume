"""CaptionsProvider: existing platform captions (not an AI model)."""

from __future__ import annotations

from ..errors import ErrorCode, Stage, VideoKnowledgeError
from ..models import TranscriptResult
from ..settings import Settings
from ..video.extractor import YtDlpExtractor
from ..video.metadata import base_language, select_caption_track
from .base import MediaAsset, ProviderStatus
from .caption_formats import parse_caption_file

_MIN_CHARS = 20


class CaptionsProvider:
    name = "captions"
    method = "captions"
    uploads_audio = False

    def __init__(self, settings: Settings, extractor: YtDlpExtractor) -> None:
        self._settings = settings
        self._extractor = extractor

    def status(self) -> ProviderStatus:
        return ProviderStatus(
            self.name, True, "uses captions published on the platform when they exist"
        )

    async def transcribe(
        self,
        media: MediaAsset,
        language: str | None = None,
        include_timestamps: bool = True,
        include_speakers: bool = True,
    ) -> TranscriptResult:
        metadata = media.metadata
        preferred = [language] if language else []
        preferred += self._settings.extractor.subtitle_languages
        track = select_caption_track(
            metadata.caption_tracks,
            original_language=metadata.language,
            preferred_languages=preferred,
        )
        if track is None:
            raise VideoKnowledgeError(
                ErrorCode.NO_CAPTIONS,
                "The video has no usable captions in its original language.",
                recovery="The audio will be transcribed by the configured provider instead.",
                stage=Stage.EXTRACTION,
            )
        path = await self._extractor.download_captions(
            media.ref, track, media.work_dir / "captions"
        )
        fmt = path.suffix.lstrip(".")
        try:
            segments = parse_caption_file(
                path.read_text(encoding="utf-8-sig", errors="replace"), fmt
            )
        except (ValueError, KeyError) as exc:
            raise VideoKnowledgeError(
                ErrorCode.TRANSCRIPTION_FAILED,
                f"The {fmt} caption file could not be parsed.",
                stage=Stage.TRANSCRIPTION,
            ) from exc
        if sum(len(s.text) for s in segments) < _MIN_CHARS:
            raise VideoKnowledgeError(
                ErrorCode.NO_CAPTIONS,
                "The captions are empty or too short to be useful.",
                stage=Stage.EXTRACTION,
            )
        notes = []
        if track.kind == "auto":
            notes.append("Automatic (ASR) captions: names and technical terms may be wrong.")
        lang = track.language.removesuffix("-orig")
        return TranscriptResult(
            segments=segments,
            language=base_language(lang) or metadata.language,
            method="captions",
            provider=self.name,
            model=None,
            captions_kind=track.kind,
            source_format=fmt,
            notes=notes,
        )
