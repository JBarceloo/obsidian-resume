from __future__ import annotations

import json
from pathlib import Path

import pytest

from video_knowledge_mcp.settings import Settings

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Never read the developer's real config, .env or XDG dirs during tests."""
    for var in ("VIDEO_KNOWLEDGE_CONFIG", "VIDEO_KNOWLEDGE_VAULT_PATH", "GEMINI_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("VIDEO_KNOWLEDGE_ENV_FILE", str(tmp_path / "no.env"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg-data"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    path = tmp_path / "vault"
    path.mkdir()
    (path / ".obsidian").mkdir()
    return path


@pytest.fixture
def settings(tmp_path: Path, vault: Path) -> Settings:
    data = {
        "vault": {"path": str(vault)},
        "storage": {
            "state_db": str(tmp_path / "state" / "state.db"),
            "temp_dir": str(tmp_path / "cache"),
        },
    }
    return Settings.model_validate(data)


def load_fixture_json(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))
