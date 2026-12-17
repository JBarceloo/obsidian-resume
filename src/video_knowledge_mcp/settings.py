"""Configuration loading.

Sources, in increasing priority:

1. Built-in defaults (this module).
2. TOML file: ``$VIDEO_KNOWLEDGE_CONFIG`` or ``~/.config/video-knowledge-mcp/config.toml``.
3. ``VIDEO_KNOWLEDGE_VAULT_PATH`` from the dotenv file below (the recommended place for
   the vault path).
4. Environment overrides: ``VIDEO_KNOWLEDGE_VAULT_PATH``, ``VIDEO_KNOWLEDGE_LOG_LEVEL``.

Secrets never live in the TOML file. Provider keys are read from the process
environment or from a dotenv file (``$VIDEO_KNOWLEDGE_ENV_FILE`` or
``~/.config/video-knowledge-mcp/.env``) that is parsed into a private mapping
and never exported to child processes.
"""

from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, field_validator

from . import compat
from .errors import ErrorCode, Stage, VideoKnowledgeError

APP_DIR_NAME = "video-knowledge-mcp"


def _expand_binary(value: object) -> object:
    """Expand ``~`` and variables in binary paths; bare names stay PATH lookups.

    A backslash also marks a path, so Windows paths such as
    ``%LOCALAPPDATA%\\whisper\\whisper-cli.exe`` are expanded too.
    """
    if isinstance(value, str) and ("/" in value or "\\" in value or value.startswith("~")):
        return os.path.expanduser(os.path.expandvars(value.strip()))
    return value


TranscriptionStrategy = Literal["auto", "captions", "provider", "local"]
ProviderName = Literal["gemini", "whisper_cpp"]
CookieBrowser = Literal["none", "firefox", "chromium", "chrome", "brave"]


def _xdg(var: str, fallback: str) -> Path:
    value = os.environ.get(var)
    return Path(value) if value else Path.home() / fallback


def _windows_dir(var: str, fallback: str) -> Path:
    value = os.environ.get(var)
    return Path(value) if value else Path.home() / fallback


# XDG variables win everywhere. Without them, Windows uses %APPDATA% (config,
# roams with the profile) and %LOCALAPPDATA% (state and cache, machine-local).
def default_config_dir() -> Path:
    if compat.IS_WINDOWS and not os.environ.get("XDG_CONFIG_HOME"):
        return _windows_dir("APPDATA", "AppData/Roaming") / APP_DIR_NAME
    return _xdg("XDG_CONFIG_HOME", ".config") / APP_DIR_NAME


def default_data_dir() -> Path:
    if compat.IS_WINDOWS and not os.environ.get("XDG_DATA_HOME"):
        return _windows_dir("LOCALAPPDATA", "AppData/Local") / APP_DIR_NAME / "data"
    return _xdg("XDG_DATA_HOME", ".local/share") / APP_DIR_NAME


def default_cache_dir() -> Path:
    if compat.IS_WINDOWS and not os.environ.get("XDG_CACHE_HOME"):
        return _windows_dir("LOCALAPPDATA", "AppData/Local") / APP_DIR_NAME / "cache"
    return _xdg("XDG_CACHE_HOME", ".cache") / APP_DIR_NAME


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class AppSettings(_Section):
    name: str = "video-knowledge"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    max_job_concurrency: int = Field(default=1, ge=1, le=4)
    max_video_duration_minutes: int = Field(default=240, ge=1)
    max_download_size_mb: int = Field(default=1500, ge=1)
    job_timeout_seconds: int = Field(default=1800, ge=30)
    metadata_timeout_seconds: int = Field(default=90, ge=5)
    max_wait_seconds: int = Field(default=25, ge=0, le=55)


class VaultSettings(_Section):
    path: Path | None = None
    articles_dir: str = "Articles"
    transcripts_dir: str = "Sources/Transcripts"
    knowledge_dir: str = "Knowledge"
    topics_dir: str = "Topics"
    default_concept_folder: str = "General"
    dashboards_dir: str = "Dashboards"
    web_sources_dir: str = "Sources/Web"
    syntheses_dir: str = "Syntheses"
    create_concept_notes: bool = True
    # Folders the knowledge graph never reads or writes (relative to the vault).
    excluded_folders: list[str] = Field(default_factory=lambda: [".obsidian", ".trash", ".git"])

    @field_validator("path", mode="before")
    @classmethod
    def _expand(cls, value: object) -> object:
        if isinstance(value, str) and value.strip():
            return Path(os.path.expandvars(value)).expanduser()
        if isinstance(value, str):
            return None
        return value


class ExtractorSettings(_Section):
    binary: str = "yt-dlp"

    _binary = field_validator("binary", mode="before")(_expand_binary)
    allowed_domains: list[str] = Field(
        default_factory=lambda: ["youtube.com", "youtu.be", "x.com", "twitter.com"]
    )
    cookies_from_browser: CookieBrowser = "none"
    prefer_subtitles: bool = True
    subtitle_languages: list[str] = Field(default_factory=lambda: ["es", "en", "und"])
    # yt-dlp needs a JavaScript runtime for YouTube. Entries use yt-dlp syntax
    # RUNTIME[:PATH], e.g. "node" or "deno:/usr/bin/deno".
    js_runtimes: list[str] = Field(default_factory=lambda: ["node"])
    socket_timeout_seconds: int = Field(default=30, ge=5)


_DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)


class WebSettings(_Section):
    enabled: bool = True
    defuddle_binary: str = "defuddle"
    node_binary: str = "node"
    # PDFs (links and local files) are read with poppler's tools.
    pdftotext_binary: str = "pdftotext"
    pdfinfo_binary: str = "pdfinfo"

    _binaries = field_validator(
        "defuddle_binary", "node_binary", "pdftotext_binary", "pdfinfo_binary", mode="before"
    )(_expand_binary)
    # Many sites block non-browser agents, so the default looks like a desktop browser.
    user_agent: str = _DEFAULT_USER_AGENT
    timeout_seconds: int = Field(default=20, ge=5)
    # Whole fetch, redirects and body included: a server sending a byte at a time stops here.
    fetch_deadline_seconds: int = Field(default=60, ge=1)
    max_page_mb: int = Field(default=5, ge=1, le=50)
    max_redirects: int = Field(default=5, ge=0, le=10)
    extract_timeout_seconds: int = Field(default=60, ge=5)
    min_words: int = Field(default=150, ge=0)
    max_pdf_mb: int = Field(default=50, ge=1, le=500)
    max_pdf_pages: int = Field(default=500, ge=1)
    # extract_pdf_file reads local PDFs only inside these folders (symlinks resolved).
    pdf_dirs: list[Path] = Field(default_factory=lambda: [Path("~")], min_length=1)

    @field_validator("pdf_dirs", mode="after")
    @classmethod
    def _expand_pdf_dirs(cls, value: list[Path]) -> list[Path]:
        return [Path(os.path.expandvars(str(p))).expanduser() for p in value]

    # X Articles are read from this public FxTwitter API (X serves them only to its app).
    x_article_api: str = "https://api.fxtwitter.com"


class MediaSettings(_Section):
    ffmpeg_binary: str = "ffmpeg"
    ffprobe_binary: str = "ffprobe"

    _binaries = field_validator("ffmpeg_binary", "ffprobe_binary", mode="before")(_expand_binary)


class TranscriptionSettings(_Section):
    strategy: TranscriptionStrategy = "auto"
    provider: ProviderName = "gemini"
    prefer_captions: bool = True
    fallback_to_local: bool = True
    save_timestamps: bool = True
    save_speakers: bool = True
    # Auto-translated captions are a derived representation, never the original.
    allow_translated_captions: bool = False


class GeminiSettings(_Section):
    enabled: bool = True
    model: str = "gemini-4-hydrogen"
    api_key_env: str = "GEMINI_API_KEY"
    # Public YouTube videos can be passed by URL (preview feature) instead of
    # uploading audio. Falls back to audio upload on failure.
    youtube_url_input: bool = True
    chunk_seconds: int = Field(default=900, ge=60)
    request_timeout_seconds: int = Field(default=600, ge=30)
    max_retries: int = Field(default=3, ge=0, le=6)
    upload_poll_timeout_seconds: int = Field(default=300, ge=10)


class WhisperCppSettings(_Section):
    enabled: bool = False
    binary: str = "whisper-cli"
    model: Path | None = None
    backend: Literal["auto", "vulkan", "cpu"] = "auto"
    language: str = "auto"
    threads: int = Field(default=0, ge=0, description="0 means auto (cpu count, max 8)")
    timeout_seconds: int = Field(default=3600, ge=60)

    _binary = field_validator("binary", mode="before")(_expand_binary)

    @field_validator("model", mode="before")
    @classmethod
    def _expand(cls, value: object) -> object:
        if isinstance(value, str) and value.strip():
            return Path(os.path.expandvars(value)).expanduser()
        if isinstance(value, str):
            return None
        return value


class ProvidersSettings(_Section):
    gemini: GeminiSettings = Field(default_factory=GeminiSettings)
    whisper_cpp: WhisperCppSettings = Field(default_factory=WhisperCppSettings)


class KnowledgeSettings(_Section):
    max_related_candidates: int = Field(default=12, ge=1, le=50)
    create_concept_note_threshold: float = Field(default=0.82, ge=0, le=1)
    link_threshold: float = Field(default=0.72, ge=0, le=1)
    # When true, every edit of an existing note becomes a proposal.
    require_approval_for_existing_note_edits: bool = False
    # Minimum agent confidence to append a backlink to an existing note without
    # review. Relations below it (and every `contradicts`) become proposals.
    backlink_min_confidence: float = Field(default=0.8, ge=0, le=1)
    duplicate_similarity_threshold: float = Field(default=0.86, ge=0.5, le=1)
    # Reserved for an optional local vector index (SPEC §8.7, later phase); not implemented.
    use_semantic_index: bool = False
    managed_section_heading: str = "Vídeos y documentos relacionados"


class StorageSettings(_Section):
    state_db: Path = Field(default_factory=lambda: default_data_dir() / "state.db")
    temp_dir: Path = Field(default_factory=lambda: default_cache_dir())
    keep_audio_days: int = Field(default=0, ge=0)
    keep_failed_jobs_days: int = Field(default=7, ge=0)

    @field_validator("state_db", "temp_dir", mode="before")
    @classmethod
    def _expand(cls, value: object) -> object:
        if isinstance(value, str):
            return Path(os.path.expandvars(value)).expanduser()
        return value


class Settings(_Section):
    app: AppSettings = Field(default_factory=AppSettings)
    vault: VaultSettings = Field(default_factory=VaultSettings)
    extractor: ExtractorSettings = Field(default_factory=ExtractorSettings)
    media: MediaSettings = Field(default_factory=MediaSettings)
    web: WebSettings = Field(default_factory=WebSettings)
    transcription: TranscriptionSettings = Field(default_factory=TranscriptionSettings)
    providers: ProvidersSettings = Field(default_factory=ProvidersSettings)
    knowledge: KnowledgeSettings = Field(default_factory=KnowledgeSettings)
    storage: StorageSettings = Field(default_factory=StorageSettings)

    # Not part of the TOML schema: secret values loaded from env/dotenv.
    _secrets: dict[str, str] = PrivateAttr(default_factory=dict)
    _config_path: Path | None = PrivateAttr(default=None)

    def secret(self, name: str) -> str | None:
        """Return a secret by env var name; process env wins over dotenv."""
        value = os.environ.get(name) or self._secrets.get(name)
        return value.strip() if value and value.strip() else None

    @property
    def config_path(self) -> Path | None:
        return self._config_path

    def require_vault(self) -> Path:
        path = self.vault.path
        if path is None:
            raise VideoKnowledgeError(
                ErrorCode.VAULT_NOT_CONFIGURED,
                "No Obsidian vault is configured.",
                recovery=(
                    f"Set VIDEO_KNOWLEDGE_VAULT_PATH in {default_config_dir() / '.env'} "
                    "(or [vault].path in config.toml), then restart the MCP server."
                ),
                stage=Stage.CONFIGURATION,
            )
        if not path.is_dir():
            raise VideoKnowledgeError(
                ErrorCode.VAULT_NOT_CONFIGURED,
                "The configured vault path does not exist or is not a directory.",
                recovery="Fix VIDEO_KNOWLEDGE_VAULT_PATH in the .env file (or [vault].path).",
                stage=Stage.CONFIGURATION,
            )
        return path


def parse_dotenv(text: str) -> dict[str, str]:
    """Minimal dotenv parser: KEY=VALUE lines, comments, optional quotes/export."""
    values: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        key, _, value = line.partition("=")
        key = key.strip()
        if not key.replace("_", "").isalnum():
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        values[key] = value
    return values


def resolve_config_path(explicit: str | os.PathLike[str] | None = None) -> Path:
    if explicit:
        return Path(explicit).expanduser()
    env = os.environ.get("VIDEO_KNOWLEDGE_CONFIG")
    if env:
        return Path(env).expanduser()
    return default_config_dir() / "config.toml"


def load_settings(config_path: str | os.PathLike[str] | None = None) -> Settings:
    explicit = bool(config_path) or bool(os.environ.get("VIDEO_KNOWLEDGE_CONFIG"))
    path = resolve_config_path(config_path)
    data: dict[str, object] = {}
    if path.is_file():
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8"))
        except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
            raise VideoKnowledgeError(
                ErrorCode.VALIDATION_ERROR,
                f"Invalid configuration file {path}: {exc}",
                recovery="Fix the TOML syntax (see config.example.toml).",
                stage=Stage.CONFIGURATION,
            ) from exc
    elif explicit:
        raise VideoKnowledgeError(
            ErrorCode.VALIDATION_ERROR,
            f"Configuration file not found: {path}",
            recovery="Check --config or VIDEO_KNOWLEDGE_CONFIG and point it to an existing file.",
            stage=Stage.CONFIGURATION,
        )
    try:
        settings = Settings.model_validate(data)
    except ValueError as exc:
        raise VideoKnowledgeError(
            ErrorCode.VALIDATION_ERROR,
            f"Invalid configuration in {path}: {exc}",
            recovery="Compare your config.toml with config.example.toml.",
            stage=Stage.CONFIGURATION,
        ) from exc

    env_file = Path(
        os.environ.get("VIDEO_KNOWLEDGE_ENV_FILE") or (default_config_dir() / ".env")
    ).expanduser()
    if env_file.is_file():
        try:
            settings._secrets = parse_dotenv(env_file.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError) as exc:
            raise VideoKnowledgeError(
                ErrorCode.VALIDATION_ERROR,
                f"Could not read env file {env_file}: {exc}",
                recovery="Check permissions and UTF-8 encoding of your .env file.",
                stage=Stage.CONFIGURATION,
            ) from exc

    vault_override = (os.environ.get("VIDEO_KNOWLEDGE_VAULT_PATH") or "").strip() or (
        settings._secrets.get("VIDEO_KNOWLEDGE_VAULT_PATH") or ""
    ).strip()
    if vault_override:
        settings.vault.path = Path(os.path.expandvars(vault_override)).expanduser()
    level_override = os.environ.get("VIDEO_KNOWLEDGE_LOG_LEVEL")
    if level_override and level_override.upper() in {"DEBUG", "INFO", "WARNING", "ERROR"}:
        settings.app.log_level = level_override.upper()  # type: ignore[assignment]
    settings._config_path = path if path.is_file() else None
    return settings
