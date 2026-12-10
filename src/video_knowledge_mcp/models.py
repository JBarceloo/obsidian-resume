"""Domain models shared across adapters, services and MCP tools."""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Platform = Literal["youtube", "x", "web"]
CaptionKind = Literal["manual", "auto"]
TranscriptionMethod = Literal["captions", "provider", "local", "extraction"]
# Note types written by the server, per source kind.
ARTICLE_NOTE_TYPES = frozenset({"video-article", "web-article"})
SOURCE_NOTE_TYPES = frozenset({"video-transcript", "web-source"})


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class VideoRef(StrictModel):
    """A validated reference to a supported video."""

    platform: Platform
    video_id: str
    canonical_url: str

    @property
    def source_key(self) -> str:
        return f"{self.platform}:{self.video_id}"


class WebMetadata(StrictModel):
    """A validated, fetched web page."""

    platform: Literal["web"] = "web"
    page_id: str
    canonical_url: str = Field(description="Normalized final URL after redirects.")
    requested_url: str = Field(description="Normalized URL as given.")
    title: str
    site_name: str | None = None
    author: str | None = None
    published_at: str | None = Field(default=None, description="YYYY-MM-DD when known.")
    language: str | None = None
    description: str | None = None
    domain: str
    word_count: int | None = None

    @property
    def source_key(self) -> str:
        return f"web:{self.page_id}"


class Chapter(StrictModel):
    title: str
    start_seconds: float
    end_seconds: float | None = None


class CaptionTrack(StrictModel):
    language: str = Field(description="Language code as exposed by the platform, e.g. 'en'.")
    kind: CaptionKind
    formats: list[str] = Field(default_factory=list)
    name: str | None = None
    is_original_language: bool | None = Field(
        default=None, description="True when the track matches the video's spoken language."
    )
    translated: bool = Field(
        default=False, description="True for machine translations of another caption track."
    )


class VideoMetadata(StrictModel):
    platform: Platform
    video_id: str
    canonical_url: str
    title: str
    creator: str | None = None
    creator_url: str | None = None
    duration_seconds: int | None = None
    published_at: str | None = Field(default=None, description="YYYY-MM-DD when known.")
    language: str | None = None
    availability: str | None = None
    live_status: str | None = None
    description: str | None = None
    tags: list[str] = Field(default_factory=list)
    chapters: list[Chapter] = Field(default_factory=list)
    thumbnail_url: str | None = None
    caption_tracks: list[CaptionTrack] = Field(default_factory=list)

    @property
    def source_key(self) -> str:
        return f"{self.platform}:{self.video_id}"


class TranscriptSegment(StrictModel):
    start: float = Field(ge=0, description="Start time in seconds.")
    end: float | None = Field(default=None, ge=0, description="End time in seconds.")
    text: str
    speaker: str | None = None


class TranscriptResult(StrictModel):
    segments: list[TranscriptSegment]
    language: str | None = None
    method: TranscriptionMethod
    provider: str = Field(description="Adapter that produced the text, e.g. 'captions'.")
    model: str | None = None
    captions_kind: CaptionKind | None = None
    source_format: str | None = None
    notes: list[str] = Field(default_factory=list)

    @property
    def text(self) -> str:
        return " ".join(segment.text for segment in self.segments)


class JobStatus(StrEnum):
    CREATED = "created"
    INSPECTING = "inspecting"
    EXTRACTING_CAPTIONS = "extracting_captions"
    DOWNLOADING_AUDIO = "downloading_audio"
    TRANSCRIBING = "transcribing"
    TRANSCRIPT_READY = "transcript_ready"
    ARTICLE_PENDING = "article_pending"
    SAVING = "saving"
    COMPLETED = "completed"
    FAILED = "failed"

    @property
    def is_terminal(self) -> bool:
        return self in {JobStatus.COMPLETED, JobStatus.FAILED}

    @property
    def has_transcript(self) -> bool:
        return self in {
            JobStatus.TRANSCRIPT_READY,
            JobStatus.ARTICLE_PENDING,
            JobStatus.SAVING,
            JobStatus.COMPLETED,
        }
