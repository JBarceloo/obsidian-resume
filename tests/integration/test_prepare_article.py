"""``prepare_article``: everything needed to write an article in one call."""

import json
from pathlib import Path

from mcp.client import Client

from tests.integration.test_articles import _seed
from tests.integration.test_web_articles import _seed_web
from video_knowledge_mcp.server import build_server
from video_knowledge_mcp.settings import Settings


def _error(result) -> dict:
    text = result.content[0].text
    return json.loads(text[text.index("{") :])["error"]


def _related_note(vault: Path) -> None:
    folder = vault / "Knowledge"
    folder.mkdir(parents=True, exist_ok=True)
    (vault / "Topics").mkdir(exist_ok=True)
    (vault / "Topics/AI.md").write_text("---\ntype: topic\ntitle: AI\n---\n# AI\n", "utf-8")
    (folder / "Agent memory.md").write_text(
        "---\ntype: concept\ntitle: Agent memory\n---\n# Agent memory\n\n"
        "Agent memory must be filtered before it reaches the context window.\n",
        encoding="utf-8",
    )


async def test_prepare_article_bundles_what_the_writer_needs(
    settings: Settings, vault: Path
) -> None:
    _seed(settings)
    _related_note(vault)
    async with Client(build_server(settings)) as client:
        result = await client.call_tool("prepare_article", {"job_id": "job1"})
        assert not result.is_error, result.content
        data = result.structured_content
        transcript = await client.call_tool("get_transcript", {"job_id": "job1"})
        guidelines = await client.call_tool("get_article_guidelines", {})
    assert data["job_id"] == "job1"
    assert data["source_id"] == "youtube:dQw4w9WgXcQ"
    assert data["platform"] == "youtube"
    assert data["url"] == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    assert data["title"] == "Agent memory explained"
    assert data["creator"] == "Some Channel"
    assert data["published_at"] == "2026-11-30"
    assert data["language"] == "en"
    assert data["writing_profile"]["recommended_tier"] == "standard"
    assert data["existing_article"] is None
    assert data["guidelines"] == guidelines.structured_content["guidelines"]
    assert data["transcript"] == transcript.structured_content
    assert "Knowledge/Agent memory.md" in [c["path"] for c in data["related_candidates"]]
    assert data["existing_topics"] == ["AI"]
    assert "concept_folders" in data
    assert "save_article" in data["next_step"]


async def test_guidelines_can_be_left_out(settings: Settings, vault: Path) -> None:
    _seed(settings)
    async with Client(build_server(settings)) as client:
        result = await client.call_tool(
            "prepare_article", {"job_id": "job1", "include_guidelines": False}
        )
    assert result.structured_content["guidelines"] is None
    assert result.structured_content["related_candidates"] == []


async def test_web_job_uses_the_author_and_plain_text(settings: Settings, vault: Path) -> None:
    _seed_web(settings)
    async with Client(build_server(settings)) as client:
        result = await client.call_tool("prepare_article", {"job_id": "web1"})
    data = result.structured_content
    assert data["platform"] == "web"
    assert data["creator"] == "Ana Pérez"
    assert data["title"] == "How to work with coding agents"
    assert data["transcript"]["text"].startswith("## Contexto")
    assert "[00:00]" not in data["transcript"]["text"]


async def test_a_job_without_text_is_not_ready(settings: Settings, vault: Path) -> None:
    _seed(settings, transcript=False)
    async with Client(build_server(settings)) as client:
        result = await client.call_tool("prepare_article", {"job_id": "job1"})
    assert _error(result)["code"] == "job_not_ready"


async def test_the_existing_article_is_not_its_own_candidate(
    settings: Settings, vault: Path
) -> None:
    from tests.integration.test_articles import _draft
    from video_knowledge_mcp.container import AppContainer

    _seed(settings)
    app = AppContainer(settings)
    await app.startup()
    try:
        outcome = await app.articles.save(_draft())
    finally:
        await app.shutdown()
    async with Client(build_server(settings)) as client:
        result = await client.call_tool("prepare_article", {"job_id": "job1"})
    data = result.structured_content
    assert data["existing_article"]["article_path"] == outcome.article_path
    paths = [c["path"] for c in data["related_candidates"]]
    assert outcome.article_path not in paths and outcome.transcript_path not in paths
