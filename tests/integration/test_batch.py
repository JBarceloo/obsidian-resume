"""``start_batch``: several URLs at once, one job per source."""

import json
from pathlib import Path

import httpx2
import pytest
from mcp.client import Client

from tests.fakes import fake_defuddle
from tests.integration.test_jobs import YT, FakeProvider, _container
from tests.integration.test_web_articles import BODY
from tests.integration.test_web_pages import DEFUDDLE, PAGE, X_POST, X_TWEET
from video_knowledge_mcp import container as container_module
from video_knowledge_mcp.server import build_server
from video_knowledge_mcp.settings import Settings
from video_knowledge_mcp.web.fetcher import WebFetcher

from ..conftest import load_fixture_json

JSON = {"content-type": "application/json"}
HTML = {"content-type": "text/html; charset=utf-8"}


def _handler(request: httpx2.Request) -> httpx2.Response:
    if request.url.host == "api.fxtwitter.com":
        if request.url.path == "/antibearthesis/status/2130369758831034744":
            return httpx2.Response(200, headers=JSON, content=json.dumps(X_TWEET).encode())
        return httpx2.Response(404, headers=JSON, content=b"{}")
    if request.url.path == "/missing":
        return httpx2.Response(404, headers=HTML, content=b"nope")
    return httpx2.Response(200, headers=HTML, content=b"<html><p>x</p></html>")


@pytest.fixture
def batch_settings(settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    settings.web.defuddle_binary = str(fake_defuddle(tmp_path / "defuddle", DEFUDDLE))

    async def resolve(_host: str) -> list[str]:
        return ["93.184.216.34"]

    def fetcher(web: object) -> WebFetcher:
        return WebFetcher(web, resolver=resolve, transport=httpx2.MockTransport(_handler))  # type: ignore[arg-type]

    monkeypatch.setattr(container_module, "WebFetcher", fetcher)
    info = load_fixture_json("ytdlp_youtube.json")
    app = _container(settings, tmp_path, info, gemini=FakeProvider("gemini"))
    monkeypatch.setattr("video_knowledge_mcp.server.AppContainer", lambda _s: app)
    return settings


async def test_start_batch_starts_one_job_per_source(batch_settings: Settings) -> None:
    urls = [YT, PAGE, X_POST, "ftp://example.com/a", "https://blog.example.com/missing", YT]
    async with Client(build_server(batch_settings)) as client:
        result = await client.call_tool("start_batch", {"urls": urls})
        assert not result.is_error, result.content
        data = result.structured_content
        items = data["items"]
        assert [i["url"] for i in items] == urls[:5]  # duplicates dropped, order kept
        video, page, x_post, bad, missing = items
        assert video["kind"] == "video" and video["job_id"]
        assert video["status"] in (
            "created",
            "fetching_metadata",
            "transcript_ready",
            "downloading_captions",
            "transcribing",
            "downloading_audio",
        )
        assert page["kind"] == "web" and page["status"] == "transcript_ready"
        assert page["title"] == "Cómo trabajar con agentes"
        assert x_post["kind"] == "web" and x_post["status"] == "transcript_ready"
        assert x_post["title"] == "How to master the game of money"
        assert bad["status"] == "error" and bad["error"]["code"] == "invalid_url"
        assert bad["job_id"] is None
        assert missing["status"] == "error" and missing["error"]["code"] == "page_unavailable"
        assert data["counts"] == {"started": 3, "existing": 0, "error": 2}
        assert "prepare_article" in data["next_step"]

        status = await client.call_tool(
            "get_job_status", {"job_id": video["job_id"], "wait_seconds": 5}
        )
        assert status.structured_content["job_id"] == video["job_id"]


async def test_sources_with_an_article_are_reported_not_restarted(
    batch_settings: Settings, vault: Path
) -> None:
    async with Client(build_server(batch_settings)) as client:
        first = await client.call_tool("start_batch", {"urls": [PAGE]})
        job_id = first.structured_content["items"][0]["job_id"]
        page = await client.call_tool("get_transcript", {"job_id": job_id})
        body = BODY
        saved = await client.call_tool(
            "save_article",
            {
                "job_id": job_id,
                "title": "Agentes",
                "article_markdown": body,
                "summary": "Resumen del artículo sobre agentes de programación.",
                "draft_model": "m",
            },
        )
        assert not saved.is_error, saved.content
        assert page.structured_content["complete"]
        again = await client.call_tool("start_batch", {"urls": [PAGE]})
    item = again.structured_content["items"][0]
    assert item["status"] == "existing"
    assert item["existing_article"]["article_path"].startswith("Articles/")
    assert again.structured_content["counts"] == {"started": 0, "existing": 1, "error": 0}
