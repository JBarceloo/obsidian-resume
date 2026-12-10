"""PDF text extraction with pdftotext/pdfinfo (the PDF goes in on stdin)."""

import shutil
from pathlib import Path

import pytest

from tests.fakes import make_fake_binary, make_pdf
from video_knowledge_mcp.errors import ErrorCode, VideoKnowledgeError
from video_knowledge_mcp.settings import WebSettings
from video_knowledge_mcp.web.pdf import PdfExtractor, parse_pdfinfo, text_blocks

needs_poppler = pytest.mark.skipif(
    not (shutil.which("pdftotext") and shutil.which("pdfinfo")),
    reason="pdftotext/pdfinfo (poppler) not installed",
)

SENTENCE = "Los agentes de programación necesitan revisión humana y pruebas claras. "


def test_text_blocks_joins_lines_and_hyphenated_words() -> None:
    text = (
        "Título del informe\n\n"
        "Primera línea del párrafo que se\nparte en dos con un guion de-\nciso al final.\n\n"
        "12\n\n"
        "\fSegunda página\ncon texto.\n\n\f"
    )
    assert text_blocks(text) == [
        "Título del informe",
        "Primera línea del párrafo que se parte en dos con un guion deciso al final.",
        "Segunda página con texto.",
    ]


def test_text_blocks_keeps_real_hyphens_and_drops_blank_text() -> None:
    assert text_blocks("Mapa coste-\nBeneficio y auto-\n42 casos") == [
        "Mapa coste-Beneficio y auto-42 casos"
    ]
    assert text_blocks(" \n\f\n  \f") == []


def test_parse_pdfinfo_reads_title_author_date_and_pages() -> None:
    info = parse_pdfinfo(
        "Title:           Informe anual\nAuthor:          Ana Pérez\n"
        "CreationDate:    2024-01-02T00:00:00Z\nPages:           3\nEncrypted:       no\n"
    )
    assert info == {
        "title": "Informe anual",
        "author": "Ana Pérez",
        "published_at": "2024-01-02",
        "pages": 3,
    }
    assert parse_pdfinfo("Title:  \nPages: x\n") == {}


@needs_poppler
async def test_extracts_text_and_metadata_from_a_real_pdf() -> None:
    data = make_pdf(
        [[["Informe de agentes"], [SENTENCE] * 3], [[SENTENCE] * 3]],
        {"Title": "Informe anual", "Author": "Ana", "CreationDate": "D:20240102"},
    )
    pdf = await PdfExtractor(WebSettings(min_words=10)).extract(data, fallback_title="doc.pdf")
    assert pdf.title == "Informe anual"
    assert pdf.author == "Ana"
    assert pdf.published_at == "2024-01-02"
    assert pdf.pages == 2
    assert pdf.blocks[0] == "Informe de agentes"
    assert pdf.blocks[1].startswith("Los agentes de programación necesitan")
    assert len(pdf.blocks) == 3
    assert pdf.word_count == len(" ".join(pdf.blocks).split())


@needs_poppler
@pytest.mark.parametrize(
    ("info", "expected"),
    [
        ({}, "Informe de agentes"),
        ({"Title": "Microsoft Word - borrador.docx"}, "Informe de agentes"),
        ({"Title": "   "}, "Informe de agentes"),
    ],
)
async def test_title_falls_back_to_the_first_line(info: dict, expected: str) -> None:
    data = make_pdf([[["Informe de agentes"], [SENTENCE] * 3]], info)
    pdf = await PdfExtractor(WebSettings(min_words=10)).extract(data, fallback_title="doc.pdf")
    assert pdf.title == expected


@needs_poppler
async def test_a_pdf_without_text_is_refused_as_scanned() -> None:
    data = make_pdf([[[]]])
    with pytest.raises(VideoKnowledgeError) as info:
        await PdfExtractor(WebSettings()).extract(data, fallback_title="scan.pdf")
    assert info.value.code is ErrorCode.UNSUPPORTED_CONTENT
    assert "OCR" in info.value.message


@needs_poppler
async def test_too_little_text_is_refused() -> None:
    data = make_pdf([[["Solo cuatro palabras aquí"]]])
    with pytest.raises(VideoKnowledgeError) as info:
        await PdfExtractor(WebSettings(min_words=50)).extract(data, fallback_title="x.pdf")
    assert info.value.code is ErrorCode.UNSUPPORTED_CONTENT
    assert "4 words" in info.value.message


@needs_poppler
async def test_page_limit_is_passed_to_pdftotext() -> None:
    data = make_pdf([[[SENTENCE * 2]], [["Página dos que no se lee."]]])
    pdf = await PdfExtractor(WebSettings(min_words=5, max_pdf_pages=1)).extract(
        data, fallback_title="x.pdf"
    )
    assert all("Página dos" not in block for block in pdf.blocks)
    assert pdf.pages == 2


async def test_missing_pdftotext_explains_how_to_install(tmp_path: Path) -> None:
    settings = WebSettings(pdftotext_binary=str(tmp_path / "nope"), pdfinfo_binary="nope")
    with pytest.raises(VideoKnowledgeError) as info:
        await PdfExtractor(settings).extract(make_pdf([[["x"]]]), fallback_title="x.pdf")
    assert info.value.code is ErrorCode.DEPENDENCY_MISSING
    assert "poppler" in (info.value.recovery or "")


async def test_password_protected_pdf_is_unsupported(tmp_path: Path) -> None:
    body = (
        "import sys\nsys.stdin.buffer.read()\n"
        "sys.stderr.write('Command Line Error: Incorrect password\\n')\nsys.exit(1)\n"
    )
    binary = make_fake_binary(tmp_path, "pdftotext", body)
    settings = WebSettings(pdftotext_binary=str(binary), pdfinfo_binary=str(tmp_path / "none"))
    with pytest.raises(VideoKnowledgeError) as info:
        await PdfExtractor(settings).extract(b"%PDF-1.4\n", fallback_title="x.pdf")
    assert info.value.code is ErrorCode.UNSUPPORTED_CONTENT
    assert "password" in info.value.message


async def test_other_pdftotext_failures_are_extraction_failures(tmp_path: Path) -> None:
    body = (
        "import sys\nsys.stdin.buffer.read()\n"
        "sys.stderr.write('Syntax Error: broken\\n')\nsys.exit(3)\n"
    )
    binary = make_fake_binary(tmp_path, "pdftotext", body)
    settings = WebSettings(pdftotext_binary=str(binary), pdfinfo_binary=str(tmp_path / "none"))
    with pytest.raises(VideoKnowledgeError) as info:
        await PdfExtractor(settings).extract(b"%PDF-1.4\n", fallback_title="x.pdf")
    assert info.value.code is ErrorCode.EXTRACTION_FAILED
    assert "exit 3" in info.value.message
