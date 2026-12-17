from pathlib import Path

import pytest

from video_knowledge_mcp.errors import ErrorCode, VideoKnowledgeError
from video_knowledge_mcp.settings import Settings, load_settings, parse_dotenv


def test_defaults_without_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv("VIDEO_KNOWLEDGE_CONFIG", raising=False)
    monkeypatch.delenv("VIDEO_KNOWLEDGE_ENV_FILE", raising=False)
    monkeypatch.delenv("VIDEO_KNOWLEDGE_VAULT_PATH", raising=False)
    settings = load_settings()
    assert settings.vault.path is None
    assert settings.transcription.strategy == "auto"
    assert settings.extractor.cookies_from_browser == "none"
    assert settings.config_path is None


def test_explicit_missing_config_raises(tmp_path: Path) -> None:
    with pytest.raises(VideoKnowledgeError) as exc:
        load_settings(tmp_path / "missing.toml")
    assert exc.value.code == ErrorCode.VALIDATION_ERROR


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


def test_vault_path_from_dotenv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = tmp_path / "config.toml"
    config.write_text('[vault]\npath = "~/FromToml"\n', encoding="utf-8")
    env_file = tmp_path / ".env"
    env_file.write_text('VIDEO_KNOWLEDGE_VAULT_PATH="~/Mi Vault"\n', encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv("VIDEO_KNOWLEDGE_CONFIG", raising=False)
    monkeypatch.setenv("VIDEO_KNOWLEDGE_ENV_FILE", str(env_file))
    assert load_settings().vault.path == Path.home() / "Mi Vault"
    assert load_settings(config).vault.path == Path.home() / "Mi Vault"  # .env beats TOML
    monkeypatch.setenv("VIDEO_KNOWLEDGE_VAULT_PATH", str(tmp_path))
    assert load_settings(config).vault.path == tmp_path  # the process environment wins


def test_unknown_keys_are_rejected(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text("[vault]\npaht = '/x'\n", encoding="utf-8")
    with pytest.raises(VideoKnowledgeError) as exc:
        load_settings(config)
    assert exc.value.code == ErrorCode.VALIDATION_ERROR


def test_secrets_come_from_env_or_dotenv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("# comment\nexport GEMINI_API_KEY='from-dotenv'\nOTHER=1 # trailing\n")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv("VIDEO_KNOWLEDGE_CONFIG", raising=False)
    monkeypatch.setenv("VIDEO_KNOWLEDGE_ENV_FILE", str(env_file))
    settings = load_settings()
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
    monkeypatch.setenv("USERPROFILE", "/home/someone")  # what ~ uses on a Windows host
    settings = Settings.model_validate(
        {
            "providers": {"whisper_cpp": {"binary": "~/bin/whisper-cli"}},
            "extractor": {"binary": "yt-dlp"},
        }
    )
    assert settings.providers.whisper_cpp.binary == "/home/someone/bin/whisper-cli"
    assert settings.extractor.binary == "yt-dlp"


def test_backslash_binary_paths_expand_variables(monkeypatch) -> None:
    from video_knowledge_mcp.settings import Settings

    monkeypatch.setenv("TOOLS_DIR", "C:\\tools")
    settings = Settings.model_validate(
        {"providers": {"whisper_cpp": {"binary": "$TOOLS_DIR\\whisper\\whisper-cli.exe"}}}
    )
    assert settings.providers.whisper_cpp.binary == "C:\\tools\\whisper\\whisper-cli.exe"


def test_tracebacks_and_bearer_tokens_are_redacted() -> None:
    import io
    import logging

    from video_knowledge_mcp.logging_setup import RedactingFilter, RedactingFormatter

    redactor = RedactingFilter(["AIzaSyFAKEFAKEFAKEFAKE12345"])
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(RedactingFormatter("%(message)s", redactor))
    handler.addFilter(redactor)
    logger = logging.getLogger("redaction-test")
    logger.addHandler(handler)
    try:
        raise RuntimeError("GET https://g/?key=AIzaSyFAKEFAKEFAKEFAKE12345 Bearer abcdefghijkl")
    except RuntimeError:
        logger.exception("crash")
    logger.removeHandler(handler)
    output = stream.getvalue()
    assert "AIzaSyFAKE" not in output
    assert "abcdefghijkl" not in output
    assert redactor.redact("Authorization: Bearer abc.def.ghi") == "Authorization: ***"


def test_child_env_drops_secret_like_variables(monkeypatch) -> None:
    from video_knowledge_mcp.procs import child_env, register_secret_env

    for name in ("OPENAI_KEY", "GITHUB_PAT", "ANTHROPIC_AUTH", "GEMINI_API_KEY", "MY_GEMINI"):
        monkeypatch.setenv(name, "x")
    monkeypatch.setenv("PATH", "/usr/bin")
    register_secret_env("MY_GEMINI")
    env = child_env()
    assert env["PATH"] == "/usr/bin"
    assert not {"OPENAI_KEY", "GITHUB_PAT", "ANTHROPIC_AUTH", "GEMINI_API_KEY", "MY_GEMINI"} & set(
        env
    )
