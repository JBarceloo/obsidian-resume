"""Provider construction and strategy planning."""

from __future__ import annotations

from dataclasses import dataclass

from ..errors import ErrorCode, Stage, VideoKnowledgeError
from ..settings import Settings, TranscriptionStrategy
from ..video.extractor import YtDlpExtractor
from ..video.media import MediaProcessor
from .base import ProviderStatus, TranscriptionProvider
from .captions import CaptionsProvider
from .gemini import GeminiTranscriptionProvider
from .whisper_cpp import WhisperCppProvider

AGENT_NATIVE_STATUS = ProviderStatus(
    "agent_native",
    False,
    "unsupported: neither Claude Code nor Antigravity documents a mechanism for an MCP server "
    "to hand audio to the active agent model; the agent writes, a provider transcribes",
)


@dataclass
class ProviderRegistry:
    captions: CaptionsProvider
    providers: dict[str, TranscriptionProvider]

    def get(self, name: str) -> TranscriptionProvider:
        if name == "captions":
            return self.captions
        try:
            return self.providers[name]
        except KeyError as exc:
            raise VideoKnowledgeError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                f"Unknown transcription provider '{name}'.",
                stage=Stage.CONFIGURATION,
            ) from exc


def build_registry(
    settings: Settings, extractor: YtDlpExtractor, media: MediaProcessor
) -> ProviderRegistry:
    return ProviderRegistry(
        captions=CaptionsProvider(settings, extractor),
        providers={
            "gemini": GeminiTranscriptionProvider(settings, media),
            "whisper_cpp": WhisperCppProvider(settings, media),
        },
    )


def plan_providers(settings: Settings, strategy: TranscriptionStrategy | None) -> list[str]:
    """Ordered provider names for a strategy.

    - ``captions``: platform captions only.
    - ``provider``: the configured provider (no captions), then local fallback.
    - ``local``: whisper.cpp only; audio never leaves the machine.
    - ``auto``: captions (if preferred), configured provider, local fallback.
    """
    cfg = settings.transcription
    chosen = strategy or cfg.strategy
    configured = cfg.provider
    fallback = ["whisper_cpp"] if cfg.fallback_to_local and configured != "whisper_cpp" else []
    if chosen == "captions":
        return ["captions"]
    if chosen == "local":
        return ["whisper_cpp"]
    if chosen == "provider":
        return [configured, *fallback]
    plan = ["captions"] if cfg.prefer_captions else []
    return [*plan, configured, *fallback]


def provider_statuses(settings: Settings) -> list[ProviderStatus]:
    media = MediaProcessor(settings)
    registry = build_registry(settings, YtDlpExtractor(settings), media)
    statuses = [registry.captions.status()]
    for name, provider in registry.providers.items():
        status = provider.status()
        required = name == settings.transcription.provider and settings.transcription.strategy in (
            "provider",
        )
        statuses.append(
            ProviderStatus(
                status.name,
                status.available,
                status.detail,
                optional=not required,
                uploads_audio=status.uploads_audio,
            )
        )
    statuses.append(AGENT_NATIVE_STATUS)
    return statuses
