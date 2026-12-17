"""PDF text extraction with poppler's ``pdftotext`` and ``pdfinfo`` (PDF on stdin).

The PDF bytes are piped to the binaries, never a path or a URL, so the same code
serves downloaded PDFs and local files. ``pdfinfo`` only adds metadata: when it
is missing or fails the text is still extracted.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..errors import ErrorCode, Stage, VideoKnowledgeError
from ..procs import run_command
from ..settings import WebSettings

_INSTALL = (
    "Install poppler (pdftotext and pdfinfo): `pacman -S poppler`, `apt install poppler-utils` "
    "or `brew install poppler`; or set [web] pdftotext_binary, then run "
    "`video-knowledge-mcp doctor`."
)
_DATE = re.compile(r"^(\d{4}-\d{2}-\d{2})")
# Titles that are really file names ("Microsoft Word - draft.docx", "paper.tex").
_FILE_NAME_TITLE = re.compile(r"\.(docx?|odt|rtf|pdf|tex|dvi|pptx?|xlsx?|txt|md)$", re.IGNORECASE)
_MAX_TITLE_CHARS = 200


@dataclass(frozen=True)
class ExtractedPdf:
    title: str
    author: str | None
    published_at: str | None
    pages: int | None
    word_count: int
    blocks: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def text_blocks(text: str) -> list[str]:
    """Paragraphs of ``pdftotext`` output: lines joined, page numbers dropped."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    blocks: list[str] = []
    for page in text.split("\f"):
        for paragraph in re.split(r"\n[ \t]*\n", page):
            lines = [line.strip() for line in paragraph.splitlines() if line.strip()]
            if not lines:
                continue
            joined = lines[0]
            for line in lines[1:]:
                if joined.endswith("-"):
                    # "deci-" + "sión" is one word; "coste-" + "Beneficio" keeps its hyphen.
                    if len(joined) > 1 and joined[-2].isalpha() and line[0].islower():
                        joined = joined[:-1] + line
                    else:
                        joined += line
                else:
                    joined += " " + line
            joined = " ".join(joined.split())
            if not joined.isdigit():
                blocks.append(joined)
    return blocks


def parse_pdfinfo(output: str) -> dict[str, str | int]:
    """Title, author, creation date (ISO day) and page count from ``pdfinfo -isodates``."""
    fields: dict[str, str] = {}
    for line in output.splitlines():
        key, sep, value = line.partition(":")
        if sep and value.strip():
            fields.setdefault(key.strip(), value.strip())
    info: dict[str, str | int] = {}
    if fields.get("Title"):
        info["title"] = fields["Title"]
    if fields.get("Author"):
        info["author"] = fields["Author"]
    if match := _DATE.match(fields.get("CreationDate", "")):
        info["published_at"] = match.group(1)
    if fields.get("Pages", "").isdigit():
        info["pages"] = int(fields["Pages"])
    return info


def _title(info_title: str | None, blocks: list[str], fallback: str) -> str:
    if info_title and not _FILE_NAME_TITLE.search(info_title):
        return info_title
    if blocks and len(blocks[0]) <= _MAX_TITLE_CHARS:
        return blocks[0]
    return fallback


class PdfExtractor:
    def __init__(self, settings: WebSettings) -> None:
        self._settings = settings

    async def extract(self, data: bytes, *, fallback_title: str) -> ExtractedPdf:
        settings = self._settings
        info = await self._info(data)
        try:
            result = await run_command(
                [
                    settings.pdftotext_binary,
                    "-enc",
                    "UTF-8",
                    "-l",
                    str(settings.max_pdf_pages),
                    "-",
                    "-",
                ],
                input=data,
                timeout=settings.extract_timeout_seconds,
                stage=Stage.EXTRACTION,
            )
        except VideoKnowledgeError as exc:
            if exc.code is ErrorCode.DEPENDENCY_MISSING:
                exc.recovery = _INSTALL
            raise
        if result.returncode != 0:
            stderr = result.stderr_tail()
            if "password" in stderr.lower():
                raise VideoKnowledgeError(
                    ErrorCode.UNSUPPORTED_CONTENT,
                    "The PDF is password-protected.",
                    recovery="Remove the password (save an unprotected copy) and try again.",
                    stage=Stage.EXTRACTION,
                )
            raise VideoKnowledgeError(
                ErrorCode.EXTRACTION_FAILED,
                f"pdftotext failed (exit {result.returncode}): {stderr}",
                recovery="Check that the file is a valid PDF; run `video-knowledge-mcp doctor`.",
                stage=Stage.EXTRACTION,
            )
        blocks = text_blocks(result.stdout_text)
        words = len(" ".join(blocks).split())
        if words == 0:
            raise VideoKnowledgeError(
                ErrorCode.UNSUPPORTED_CONTENT,
                "The PDF has no text layer (a scanned document); OCR is not supported.",
                recovery="Use a PDF with selectable text, or run OCR on it first (e.g. ocrmypdf).",
                stage=Stage.EXTRACTION,
            )
        if words < settings.min_words:
            raise VideoKnowledgeError(
                ErrorCode.UNSUPPORTED_CONTENT,
                f"The PDF has too little text ({words} words, minimum {settings.min_words}).",
                recovery="Use a longer document, or lower [web] min_words.",
                stage=Stage.EXTRACTION,
            )
        title = info.get("title")
        author = info.get("author")
        published = info.get("published_at")
        pages = info.get("pages")
        page_count = pages if isinstance(pages, int) else None
        notes: list[str] = []
        if page_count is not None and page_count > settings.max_pdf_pages:
            notes.append(
                f"PDF truncated to the first {settings.max_pdf_pages} of {page_count} pages "
                "(raise [web] max_pdf_pages to include more)."
            )
        return ExtractedPdf(
            title=_title(title if isinstance(title, str) else None, blocks, fallback_title),
            author=author if isinstance(author, str) else None,
            published_at=published if isinstance(published, str) else None,
            pages=page_count,
            word_count=words,
            blocks=blocks,
            notes=notes,
        )

    async def _info(self, data: bytes) -> dict[str, str | int]:
        try:
            result = await run_command(
                [self._settings.pdfinfo_binary, "-enc", "UTF-8", "-isodates", "-"],
                input=data,
                timeout=self._settings.extract_timeout_seconds,
                stage=Stage.EXTRACTION,
            )
        except VideoKnowledgeError:
            return {}  # metadata is optional; pdftotext reports real problems
        return parse_pdfinfo(result.stdout_text) if result.returncode == 0 else {}
