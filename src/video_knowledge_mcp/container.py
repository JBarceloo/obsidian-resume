"""Composition root: builds every service from :class:`Settings` once per process."""

from __future__ import annotations

import logging
from functools import cached_property

from .articles import ArticleService
from .errors import ErrorCode, Stage, VideoKnowledgeError
from .jobs.manager import JobManager
from .jobs.repository import Repository
from .knowledge.concepts import ConceptService
from .knowledge.graph import GraphService
from .knowledge.index import VaultIndex
from .knowledge.search import SearchEngine
from .knowledge.synthesis import SynthesisService
from .knowledge.topics import TopicService
from .settings import Settings
from .transcription.factory import ProviderRegistry, build_registry
from .vault.filesystem import FilesystemVault
from .video.extractor import YtDlpExtractor
from .video.media import MediaProcessor
from .web.extractor import DefuddleExtractor
from .web.fetcher import WebFetcher
from .web.service import WebPageService

logger = logging.getLogger(__name__)


def _validate_storage_outside_vault(settings: Settings) -> None:
    vault = settings.vault.path
    if not vault:
        return
    vault_real = vault.resolve()
    for path in (settings.storage.temp_dir, settings.storage.state_db.parent):
        path_real = path.resolve()
        if path_real == vault_real or vault_real in path_real.parents:
            raise VideoKnowledgeError(
                ErrorCode.VAULT_NOT_CONFIGURED,
                f"{path} is inside the vault; state and temporary audio must stay outside.",
                recovery="Move [storage].state_db and [storage].temp_dir outside the vault.",
                stage=Stage.CONFIGURATION,
            )


class AppContainer:
    def __init__(self, settings: Settings, registry: ProviderRegistry | None = None) -> None:
        _validate_storage_outside_vault(settings)
        self.settings = settings
        self.extractor = YtDlpExtractor(settings)
        self.media = MediaProcessor(settings)
        self.registry = registry or build_registry(settings, self.extractor, self.media)
        self.repository = Repository(settings.storage.state_db)
        self.jobs = JobManager(settings, self.repository, self.extractor, self.media, self.registry)

    @cached_property
    def web(self) -> WebPageService:
        return WebPageService(
            self.settings,
            self.repository,
            WebFetcher(self.settings.web),
            DefuddleExtractor(self.settings.web),
        )

    @cached_property
    def allowed_domains(self) -> list[str]:
        return list(self.settings.extractor.allowed_domains)

    # The vault is optional at startup (video tools work without it); vault
    # services are built on first use and raise vault_not_configured if missing.
    @cached_property
    def vault(self) -> FilesystemVault:
        root = self.settings.require_vault()
        lock_dir = self.settings.storage.state_db.parent / "locks"
        return FilesystemVault(root, lock_dir, self.settings.vault.excluded_folders)

    @cached_property
    def index(self) -> VaultIndex:
        return VaultIndex(self.vault, self.settings.knowledge.managed_section_heading)

    @cached_property
    def graph(self) -> GraphService:
        return GraphService(self.settings, self.vault, self.index, self.repository)

    @cached_property
    def search(self) -> SearchEngine:
        return SearchEngine(self.index)

    @cached_property
    def topics(self) -> TopicService:
        return TopicService(self.settings, self.vault, self.index, self.search)

    @cached_property
    def articles(self) -> ArticleService:
        return ArticleService(
            self.settings, self.vault, self.index, self.jobs, self.graph, self.topics
        )

    @cached_property
    def concepts(self) -> ConceptService:
        return ConceptService(
            self.settings, self.vault, self.index, self.search, self.graph, self.topics
        )

    @cached_property
    def synthesis(self) -> SynthesisService:
        return SynthesisService(self.settings, self.vault, self.index, self.search, self.topics)

    async def find_existing_article(self, platform: str, video_id: str) -> dict[str, str] | None:
        """Paths of an article already saved for this video, or None (also without a vault)."""
        try:
            return self.articles.find_existing(platform, video_id)
        except VideoKnowledgeError as exc:
            logger.info("existing-article lookup skipped: %s", exc.message)
            return None

    async def startup(self) -> None:
        _validate_storage_outside_vault(self.settings)
        self.settings.storage.temp_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.jobs.startup()

    async def shutdown(self) -> None:
        await self.jobs.shutdown()
        self.repository.close()
