"""Common provider interface.

A provider turns a :class:`MediaAsset` into a :class:`TranscriptResult`. Audio is
downloaded lazily: caption-based providers never trigger a download, and
URL-capable providers only download when URL input is not possible.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol, runtime_checkable

from ..models import TranscriptionMethod, TranscriptResult, VideoMetadata, VideoRef

AudioLoader = Callable[[], Awaitable[Path]]


@dataclass
class MediaAsset:
    """Everything a provider may need about one video."""

    ref: VideoRef
    metadata: VideoMetadata
    work_dir: Path
    _audio_loader: AudioLoader | None = None
    _audio_path: Path | None = None
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    @property
    def duration_seconds(self) -> float | None:
        return float(self.metadata.duration_seconds) if self.metadata.duration_seconds else None

    @property
    def is_public(self) -> bool:
        return (self.metadata.availability or "public") == "public"

    @property
    def audio_path(self) -> Path | None:
        return self._audio_path

    async def local_audio(self) -> Path:
        """Download (once) and return the local audio file for this video."""
        async with self._lock:
            if self._audio_path is None:
                if self._audio_loader is None:
                    raise RuntimeError("no audio loader configured")
                self._audio_path = await self._audio_loader()
            return self._audio_path


@dataclass(frozen=True)
class ProviderStatus:
    name: str
    available: bool
    detail: str
    optional: bool = True
    uploads_audio: bool = False


@runtime_checkable
class TranscriptionProvider(Protocol):
    name: str
    method: TranscriptionMethod
    uploads_audio: bool

    def status(self) -> ProviderStatus: ...

    async def transcribe(
        self,
        media: MediaAsset,
        language: str | None = None,
        include_timestamps: bool = True,
        include_speakers: bool = True,
    ) -> TranscriptResult: ...
