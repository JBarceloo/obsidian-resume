"""Composition root: builds every service from :class:`Settings` once per process."""

from __future__ import annotations

import logging
from functools import cached_property

from .jobs.manager import JobManager
from .jobs.repository import Repository
from .settings import Settings
from .transcription.factory import ProviderRegistry, build_registry
from .video.extractor import YtDlpExtractor
from .video.media import MediaProcessor

logger = logging.getLogger(__name__)


class AppContainer:
    def __init__(self, settings: Settings, registry: ProviderRegistry | None = None) -> None:
        self.settings = settings
        self.extractor = YtDlpExtractor(settings)
        self.media = MediaProcessor(settings)
        self.registry = registry or build_registry(settings, self.extractor, self.media)
        self.repository = Repository(settings.storage.state_db)
        self.jobs = JobManager(settings, self.repository, self.extractor, self.media, self.registry)

    @cached_property
    def allowed_domains(self) -> list[str]:
        return list(self.settings.extractor.allowed_domains)

    async def find_existing_article(self, platform: str, video_id: str) -> dict[str, str] | None:
        """Return paths of an article already saved for this video (vault lookup)."""
        return None

    async def startup(self) -> None:
        self.settings.storage.temp_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.jobs.startup()

    async def shutdown(self) -> None:
        await self.jobs.shutdown()
        self.repository.close()
