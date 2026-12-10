"""``extract_web_page``: a web page becomes a ready job whose text reads like a transcript."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import httpx2
import pytest
from mcp.client import Client

from tests.fakes import fake_defuddle
from video_knowledge_mcp import container as container_module
from video_knowledge_mcp.server import build_server
from video_knowledge_mcp.settings import Settings
from video_knowledge_mcp.web.fetcher import WebFetcher

PARAGRAPH = (
    "Los agentes de programación funcionan mejor cuando el humano define el problema, "
    "revisa cada cambio y conserva el criterio sobre la arquitectura del sistema. "
)
MARKDOWN = (
    "## Contexto\n\n"
    + PARAGRAPH * 6
    + "\n\n```python\nprint('hola')\n\nprint('adiós')\n```\n\n## Conclusión\n\n"
    + PARAGRAPH * 4
)
BLOCKS = [
    "## Contexto",
    (PARAGRAPH * 6).strip(),
    "```python\nprint('hola')\n\nprint('adiós')\n```",
    "## Conclusión",
    (PARAGRAPH * 4).strip(),
]
DEFUDDLE = {
    "title": "Cómo trabajar con agentes",
    "author": "Ana Pérez",
    "published": "2026-11-30T08:00:00Z",
    "site": "Blog de Ana",
    "domain": "blog.example.com",
    "language": "es",
    "description": "Notas sobre agentes.",
    "contentMarkdown": MARKDOWN,
}
HTML = {"content-type": "text/html; charset=utf-8"}
PAGE = "https://blog.example.com/agentes"


def _handler(request: httpx2.Request) -> httpx2.Response:
    if request.url.path == "/old":
        return httpx2.Response(301, headers={"location": "/agentes?utm_source=feed"})
    if request.url.path == "/missing":
        return httpx2.Response(404, headers=HTML, content=b"nope")
    return httpx2.Response(200, headers=HTML, content=b"<html><head></head><p>x</p></html>")


@pytest.fixture
def web_settings(settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    settings.web.defuddle_binary = str(fake_defuddle(tmp_path / "defuddle", DEFUDDLE))

    async def resolve(_host: str) -> list[str]:
        return ["93.184.216.34"]

    def fetcher(web: object) -> WebFetcher:
        return WebFetcher(web, resolver=resolve, transport=httpx2.MockTransport(_handler))  # type: ignore[arg-type]

    monkeypatch.setattr(container_module, "WebFetcher", fetcher)
    return settings


def _error(result) -> dict:
    text = result.content[0].text
    return json.loads(text[text.index("{") :])["error"]


def _web_jobs(settings: Settings) -> list[str]:
    with closing(sqlite3.connect(settings.storage.state_db)) as conn:
        return [row[0] for row in conn.execute("SELECT job_id FROM jobs WHERE platform = 'web'")]


async def test_extract_creates_a_ready_job_with_page_metadata(web_settings: Settings) -> None:
    async with Client(build_server(web_settings)) as client:
        result = await client.call_tool("extract_web_page", {"url": PAGE + "#intro"})
        assert not result.is_error, result.content
        data = result.structured_content
        assert data["status"] == "transcript_ready"
        assert data["reused"] is False
        assert data["url"] == PAGE
        assert data["source_id"].startswith("web:") and len(data["source_id"]) == 4 + 16
        assert data["title"] == "Cómo trabajar con agentes"
        assert data["author"] == "Ana Pérez"
        assert data["site_name"] == "Blog de Ana"
        assert data["published_at"] == "2026-11-30"
        assert data["language"] == "es"
        assert data["blocks"] == len(BLOCKS)
        assert data["writing_profile"]["recommended_tier"] == "standard"
        assert data["existing_article"] is None
        assert "get_transcript" in data["next_step"] and "save_article" in data["next_step"]

        status = await client.call_tool("get_job_status", {"job_id": data["job_id"]})
        assert status.structured_content["status"] == "transcript_ready"
        assert status.structured_content["platform"] == "web"
        assert status.structured_content["writing_profile"]["recommended_tier"] == "standard"
        assert "save_article" in status.structured_content["next_step"]


async def test_page_text_is_read_as_blocks_without_timestamps(web_settings: Settings) -> None:
    async with Client(build_server(web_settings)) as client:
        job = (await client.call_tool("extract_web_page", {"url": PAGE})).structured_content
        page = (
            await client.call_tool("get_transcript", {"job_id": job["job_id"]})
        ).structured_content
        assert page["text"] == "\n\n".join(BLOCKS)
        assert "[00:00]" not in page["text"]
        assert page["method"] == "extraction"
        assert page["provider"] == "defuddle"
        assert page["total_blocks"] == len(BLOCKS)
        assert page["complete"] is True

        chunk = await client.call_tool(
            "get_transcript_chunk", {"job_id": job["job_id"], "offset": 2, "limit": 1}
        )
        assert chunk.structured_content["text"] == BLOCKS[2]
        assert chunk.structured_content["next_offset"] == 3


async def test_same_page_is_reused_unless_forced(web_settings: Settings) -> None:
    async with Client(build_server(web_settings)) as client:
        first = (await client.call_tool("extract_web_page", {"url": PAGE})).structured_content
        # A redirect plus tracking parameters lands on the same page.
        again = (
            await client.call_tool("extract_web_page", {"url": "https://blog.example.com/old"})
        ).structured_content
        assert again["reused"] is True
        assert again["job_id"] == first["job_id"]
        forced = (
            await client.call_tool("extract_web_page", {"url": PAGE, "force": True})
        ).structured_content
        assert forced["reused"] is False
        assert forced["job_id"] != first["job_id"]
        assert forced["source_id"] == first["source_id"]
    assert len(_web_jobs(web_settings)) == 2


async def test_a_failed_fetch_reports_the_error_and_creates_no_job(
    web_settings: Settings,
) -> None:
    async with Client(build_server(web_settings)) as client:
        result = await client.call_tool(
            "extract_web_page", {"url": "https://blog.example.com/missing"}
        )
        assert result.is_error
        assert _error(result)["code"] == "page_unavailable"
    assert _web_jobs(web_settings) == []


async def test_video_urls_are_refused(web_settings: Settings) -> None:
    async with Client(build_server(web_settings)) as client:
        result = await client.call_tool(
            "extract_web_page", {"url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ"}
        )
        assert result.is_error
        error = _error(result)
        assert error["code"] == "unsupported_content"
        assert "start_transcription" in error["recovery"]


async def test_disabled_web_articles_are_reported(web_settings: Settings) -> None:
    web_settings.web.enabled = False
    async with Client(build_server(web_settings)) as client:
        result = await client.call_tool("extract_web_page", {"url": PAGE})
        assert result.is_error
        assert "[web] enabled" in _error(result)["recovery"]
    assert _web_jobs(web_settings) == []


X_POST = "https://x.com/antibearthesis/status/2130369758831034744"
X_PARAGRAPH = "Wealth is the number of months you can say no to a boss. " * 30
X_TWEET = {
    "code": 200,
    "message": "OK",
    "tweet": {
        "url": X_POST,
        "id": "2130369758831034744",
        "lang": "en",
        "author": {"name": "Noah", "screen_name": "antibearthesis"},
        "article": {
            "id": "2130338032037294080",
            "title": "How to master the game of money",
            "preview_text": "One page, one day a year.",
            "created_at": "2026-12-08T18:31:45.000Z",
            "content": {
                "blocks": [
                    {"type": "header-one", "text": "1. Nobody can predict the market."},
                    {"type": "unstyled", "text": X_PARAGRAPH.strip()},
                    {
                        "type": "atomic",
                        "text": " ",
                        "entityRanges": [{"key": 0, "offset": 0, "length": 1}],
                    },
                    {"type": "unordered-list-item", "text": "Runway"},
                    {"type": "unordered-list-item", "text": "Enough"},
                ],
                "entityMap": [{"key": "0", "value": {"type": "MEDIA", "data": {}}}],
            },
        },
    },
}


@pytest.fixture
def x_settings(web_settings: Settings, monkeypatch: pytest.MonkeyPatch) -> list[httpx2.Request]:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        if request.url.host != "api.fxtwitter.com":
            return httpx2.Response(500)
        json_headers = {"content-type": "application/json; charset=utf-8"}
        if request.url.path == "/antibearthesis/status/2130369758831034744":
            return httpx2.Response(200, headers=json_headers, content=json.dumps(X_TWEET).encode())
        if request.url.path == "/u/status/1":
            plain = {"code": 200, "tweet": {"id": "1", "text": "a video post", "article": None}}
            return httpx2.Response(200, headers=json_headers, content=json.dumps(plain).encode())
        return httpx2.Response(404, headers=json_headers, content=b'{"code": 404}')

    async def resolve(_host: str) -> list[str]:
        return ["93.184.216.34"]

    def fetcher(web: object) -> WebFetcher:
        return WebFetcher(web, resolver=resolve, transport=httpx2.MockTransport(handler))  # type: ignore[arg-type]

    monkeypatch.setattr(container_module, "WebFetcher", fetcher)
    return seen


async def test_an_x_article_post_becomes_a_ready_job(
    web_settings: Settings, x_settings: list[httpx2.Request]
) -> None:
    async with Client(build_server(web_settings)) as client:
        result = await client.call_tool("extract_web_page", {"url": X_POST + "?s=20"})
        assert not result.is_error, result.content
        data = result.structured_content
        assert data["status"] == "transcript_ready"
        assert data["url"] == X_POST
        assert data["title"] == "How to master the game of money"
        assert data["author"] == "Noah (@antibearthesis)"
        assert data["site_name"] == "X"
        assert data["published_at"] == "2026-12-08"
        assert data["language"] == "en"
        assert data["blocks"] == 3
        assert data["word_count"] > 300

        text = await client.call_tool("get_transcript", {"job_id": data["job_id"]})
        body = text.structured_content["text"]
        assert body.startswith("# 1. Nobody can predict the market.\n\nWealth is")
        assert body.endswith("- Runway\n- Enough")

        again = await client.call_tool("extract_web_page", {"url": X_POST})
        assert again.structured_content["reused"] is True
    assert next(str(r.url) for r in x_settings) == (
        "https://api.fxtwitter.com/antibearthesis/status/2130369758831034744"
    )


async def test_an_x_post_without_an_article_points_to_the_video_tools(
    web_settings: Settings, x_settings: list[httpx2.Request]
) -> None:
    async with Client(build_server(web_settings)) as client:
        result = await client.call_tool("extract_web_page", {"url": "https://x.com/u/status/1"})
        assert result.is_error
        error = _error(result)
        assert error["code"] == "unsupported_content"
        assert "start_transcription" in error["recovery"]
    assert _web_jobs(web_settings) == []


async def test_a_missing_x_post_is_page_unavailable(
    web_settings: Settings, x_settings: list[httpx2.Request]
) -> None:
    async with Client(build_server(web_settings)) as client:
        result = await client.call_tool("extract_web_page", {"url": "https://x.com/u/status/2"})
        assert _error(result)["code"] == "page_unavailable"


async def test_an_x_article_link_asks_for_the_post_url(web_settings: Settings) -> None:
    async with Client(build_server(web_settings)) as client:
        result = await client.call_tool(
            "extract_web_page", {"url": "https://x.com/i/article/2130338032037294080"}
        )
        error = _error(result)
        assert error["code"] == "unsupported_content"
        assert "/status/" in error["recovery"]
