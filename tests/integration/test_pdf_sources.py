"""PDF sources: a PDF link (``extract_web_page``) or a local file becomes a ready job."""

import json
import os
import shutil
from pathlib import Path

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


@pytest.fixture
def docs(pdf_settings: Settings, tmp_path: Path) -> Path:
    folder = tmp_path / "docs"
    folder.mkdir()
    pdf_settings.web.pdf_dirs = [folder]
    return folder


async def _extract_file(settings: Settings, path: str, **extra) -> object:
    async with Client(build_server(settings)) as client:
        return await client.call_tool("extract_pdf_file", {"path": path, **extra})


async def test_a_local_pdf_becomes_a_ready_job_identified_by_content(
    pdf_settings: Settings, docs: Path
) -> None:
    original = docs / "informe agentes.pdf"
    original.write_bytes(PDF)
    async with Client(build_server(pdf_settings)) as client:
        result = await client.call_tool("extract_pdf_file", {"path": str(original)})
        assert not result.is_error, result.content
        data = result.structured_content
        assert data["status"] == "transcript_ready" and data["reused"] is False
        assert data["url"] == original.resolve().as_uri()
        assert data["title"] == "Informe sobre agentes de programación"
        assert data["blocks"] == 3
        assert "get_transcript" in data["next_step"]

        moved = docs / "sub" / "copia.pdf"
        moved.parent.mkdir()
        moved.write_bytes(PDF)
        again = (
            await client.call_tool("extract_pdf_file", {"path": str(moved)})
        ).structured_content
        assert again["reused"] is True and again["job_id"] == data["job_id"]
        forced = (
            await client.call_tool("extract_pdf_file", {"path": str(moved), "force": True})
        ).structured_content
        assert forced["reused"] is False and forced["source_id"] == data["source_id"]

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


async def test_home_relative_paths_are_expanded(
    pdf_settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    pdf_settings.web.pdf_dirs = [tmp_path]
    (tmp_path / "a.pdf").write_bytes(PDF)
    result = await _extract_file(pdf_settings, "~/a.pdf")
    assert not result.is_error, result.content


@pytest.mark.parametrize(
    ("make", "code", "fragment"),
    [
        (lambda docs, tmp: "relativo.pdf", "validation_error", "absolute"),
        (lambda docs, tmp: str(docs / "no-existe.pdf"), "validation_error", "not found"),
        (lambda docs, tmp: str(docs), "validation_error", "not a file"),
        (lambda docs, tmp: str(_write(tmp / "fuera.pdf", PDF)), "path_rejected", "pdf_dirs"),
        (
            lambda docs, tmp: str(_link(docs / "enlace.pdf", _write(tmp / "fuera2.pdf", PDF))),
            "path_rejected",
            "pdf_dirs",
        ),
        (
            lambda docs, tmp: str(_write(docs / "nota.pdf", b"solo texto")),
            "unsupported_content",
            "not a PDF",
        ),
    ],
)
async def test_bad_local_paths_are_refused_without_a_job(
    pdf_settings: Settings, docs: Path, tmp_path: Path, make, code: str, fragment: str
) -> None:
    result = await _extract_file(pdf_settings, make(docs, tmp_path))
    assert result.is_error
    error = _error(result)
    assert error["code"] == code
    assert fragment in error["message"] + (error.get("recovery") or "")
    assert _web_jobs(pdf_settings) == []


async def test_a_local_pdf_over_the_size_limit_is_refused(
    pdf_settings: Settings, docs: Path
) -> None:
    pdf_settings.web.max_pdf_mb = 1
    big = _write(docs / "grande.pdf", b"%PDF-1.4\n" + b"x" * (1024 * 1024 + 10))
    result = await _extract_file(pdf_settings, str(big))
    error = _error(result)
    assert error["code"] == "limit_exceeded"
    assert "max_pdf_mb" in (error.get("recovery") or "")


def _write(path: Path, data: bytes) -> Path:
    path.write_bytes(data)
    return path


def _link(link: Path, target: Path) -> Path:
    link.symlink_to(target)
    return link


async def test_a_path_with_a_nul_byte_is_a_validation_error(
    pdf_settings: Settings, docs: Path
) -> None:
    result = await _extract_file(pdf_settings, str(docs / "ok.pdf") + "\x00.pdf")
    assert _error(result)["code"] == "validation_error"


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="needs file permissions")
async def test_an_unreadable_pdf_is_a_validation_error(pdf_settings: Settings, docs: Path) -> None:
    locked = _write(docs / "bloqueado.pdf", PDF)
    locked.chmod(0)
    try:
        error = _error(await _extract_file(pdf_settings, str(locked)))
    finally:
        locked.chmod(0o644)
    assert error["code"] == "validation_error"
    assert "cannot be read" in error["message"]
