"""Composition root: builds every service from :class:`Settings` once per process."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from functools import cached_property

from .settings import Settings
from .video.extractor import YtDlpExtractor

logger = logging.getLogger(__name__)


@dataclass
class AppContainer:
    settings: Settings
    extractor: YtDlpExtractor = field(init=False)

    def __post_init__(self) -> None:
        self.extractor = YtDlpExtractor(self.settings)

    @cached_property
    def allowed_domains(self) -> list[str]:
        return list(self.settings.extractor.allowed_domains)

    async def find_existing_article(self, platform: str, video_id: str) -> dict[str, str] | None:
        """Return paths of an article already saved for this video (vault lookup)."""
        return None

    async def startup(self) -> None:
        self.settings.storage.temp_dir.mkdir(parents=True, exist_ok=True, mode=0o700)

    async def shutdown(self) -> None:
        return None
