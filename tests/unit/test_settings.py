from pathlib import Path

import pytest

from video_knowledge_mcp.errors import ErrorCode, VideoKnowledgeError
from video_knowledge_mcp.settings import Settings, load_settings, parse_dotenv


def test_defaults_without_config(tmp_path: Path) -> None:
    settings = load_settings(tmp_path / "missing.toml")
    assert settings.vault.path is None
    assert settings.transcription.strategy == "auto"
    assert settings.extractor.cookies_from_browser == "none"
    assert settings.config_path is None


def test_toml_and_env_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = tmp_path / "config.toml"
    config.write_text(
        '[vault]\npath = "~/Notes"\n[providers.gemini]\nmodel = "my-model"\n'
        '[transcription]\nstrategy = "local"\n',
        encoding="utf-8",
    )
    settings = load_settings(config)
    assert settings.vault.path == Path.home() / "Notes"
    assert settings.providers.gemini.model == "my-model"
    assert settings.transcription.strategy == "local"
    monkeypatch.setenv("VIDEO_KNOWLEDGE_VAULT_PATH", str(tmp_path))
    assert load_settings(config).vault.path == tmp_path


def test_unknown_keys_are_rejected(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text("[vault]\npaht = '/x'\n", encoding="utf-8")
    with pytest.raises(VideoKnowledgeError) as exc:
        load_settings(config)
    assert exc.value.code == ErrorCode.VALIDATION_ERROR


def test_secrets_come_from_env_or_dotenv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("# comment\nexport GEMINI_API_KEY='from-dotenv'\nOTHER=1 # trailing\n")
    monkeypatch.setenv("VIDEO_KNOWLEDGE_ENV_FILE", str(env_file))
    settings = load_settings(tmp_path / "missing.toml")
    assert settings.secret("GEMINI_API_KEY") == "from-dotenv"
    monkeypatch.setenv("GEMINI_API_KEY", "from-env")
    assert settings.secret("GEMINI_API_KEY") == "from-env"
    # Secrets are never part of the serialized configuration.
    assert "from-dotenv" not in Settings.model_dump_json(settings)


def test_parse_dotenv_edge_cases() -> None:
    assert parse_dotenv('A="x y"\nB=z # c\nbad line\n=nokey\nC=') == {"A": "x y", "B": "z", "C": ""}


def test_require_vault(tmp_path: Path) -> None:
    settings = Settings()
    with pytest.raises(VideoKnowledgeError) as exc:
        settings.require_vault()
    assert exc.value.code == ErrorCode.VAULT_NOT_CONFIGURED
    settings.vault.path = tmp_path
    assert settings.require_vault() == tmp_path


def test_binary_paths_expand_home(monkeypatch) -> None:
    from video_knowledge_mcp.settings import Settings

    monkeypatch.setenv("HOME", "/home/someone")
    settings = Settings.model_validate(
        {
            "providers": {"whisper_cpp": {"binary": "~/bin/whisper-cli"}},
            "extractor": {"binary": "yt-dlp"},
        }
    )
    assert settings.providers.whisper_cpp.binary == "/home/someone/bin/whisper-cli"
    assert settings.extractor.binary == "yt-dlp"
