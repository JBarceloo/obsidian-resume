"""PDF sources: a PDF link (``extract_web_page``) or a local file becomes a ready job."""

import json
import shutil

import httpx2
import pytest
from mcp.client import Client

from tests.fakes import make_pdf
from tests.integration.test_web_articles import BODY
from tests.integration.test_web_pages import _web_jobs
from video_knowledge_mcp import container as container_module
from video_knowledge_mcp.server import build_server
from video_knowledge_mcp.settings import Settings
from video_knowledge_mcp.web.fetcher import WebFetcher

pytestmark = pytest.mark.skipif(
    not (shutil.which("pdftotext") and shutil.which("pdfinfo")),
    reason="pdftotext/pdfinfo (poppler) not installed",
)

SENTENCE = "Los agentes de programación rinden más con revisión humana y pruebas claras. "
PDF = make_pdf(
    [[["Informe sobre agentes"], [SENTENCE] * 4], [[SENTENCE] * 4]],
    {
        "Title": "Informe sobre agentes de programación",
        "Author": "Ana Pérez",
        "CreationDate": "D:20240102",
    },
)
PDF_URL = "https://papers.example.com/informe.pdf"
PDF_HEADERS = {"content-type": "application/pdf"}


def _handler(request: httpx2.Request) -> httpx2.Response:
    if request.url.path == "/old.pdf":
        return httpx2.Response(302, headers={"location": "/informe.pdf?utm_source=x"})
    if request.url.path == "/scan.pdf":
        return httpx2.Response(200, headers=PDF_HEADERS, content=make_pdf([[[]]]))
    return httpx2.Response(200, headers=PDF_HEADERS, content=PDF)


@pytest.fixture
def pdf_settings(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Settings:
    settings.web.min_words = 20

    async def resolve(_host: str) -> list[str]:
        return ["93.184.216.34"]

    def fetcher(web: object) -> WebFetcher:
        return WebFetcher(web, resolver=resolve, transport=httpx2.MockTransport(_handler))  # type: ignore[arg-type]

    monkeypatch.setattr(container_module, "WebFetcher", fetcher)
    return settings


def _error(result) -> dict:
    text = result.content[0].text
    return json.loads(text[text.index("{") :])["error"]


async def test_a_pdf_link_becomes_a_ready_job(pdf_settings: Settings) -> None:
    async with Client(build_server(pdf_settings)) as client:
        result = await client.call_tool("extract_web_page", {"url": PDF_URL})
        assert not result.is_error, result.content
        data = result.structured_content
        assert data["status"] == "transcript_ready"
        assert data["url"] == PDF_URL
        assert data["title"] == "Informe sobre agentes de programación"
        assert data["author"] == "Ana Pérez"
        assert data["published_at"] == "2024-01-02"
        assert data["site_name"] is None
        assert data["blocks"] == 3
        page = (
            await client.call_tool("get_transcript", {"job_id": data["job_id"]})
        ).structured_content
        assert page["provider"] == "pdftotext"
        assert page["text"].startswith("Informe sobre agentes\n\nLos agentes de programación")

        again = (
            await client.call_tool(
                "extract_web_page", {"url": "https://papers.example.com/old.pdf"}
            )
        ).structured_content
        assert again["reused"] is True and again["job_id"] == data["job_id"]

        saved = await client.call_tool(
            "save_article",
            {
                "job_id": data["job_id"],
                "title": "Informe sobre agentes",
                "article_markdown": BODY,
                "summary": "Qué dice el informe sobre agentes de programación.",
                "draft_model": "test-model",
            },
        )
        assert not saved.is_error, saved.content
        assert saved.structured_content["status"] == "created"


async def test_a_scanned_pdf_link_is_refused_without_a_job(pdf_settings: Settings) -> None:
    async with Client(build_server(pdf_settings)) as client:
        result = await client.call_tool(
            "extract_web_page", {"url": "https://papers.example.com/scan.pdf"}
        )
        assert result.is_error
        error = _error(result)
        assert error["code"] == "unsupported_content"
        assert "OCR" in error["message"]
    assert _web_jobs(pdf_settings) == []
