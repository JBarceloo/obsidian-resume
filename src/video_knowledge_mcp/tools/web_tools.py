"""Web page tools: fetch and extract an article page into a ready job."""

from typing import Annotated

from mcp.server.mcpserver import Context, MCPServer
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from ..container import AppContainer
from ..jobs.repository import JobRecord
from ..models import JobStatus, WebMetadata
from ..writing import WritingProfile, writing_profile
from .common import WEB_NOTICE, ExistingArticle, container, tool_errors


class WebPageResult(BaseModel):
    job_id: str
    status: JobStatus
    reused: bool
    source_id: str
    url: str = Field(description="Final page URL after redirects, without tracking parameters.")
    title: str
    site_name: str | None = None
    author: str | None = None
    published_at: str | None = None
    language: str | None = None
    word_count: int | None = None
    characters: int
    blocks: int = Field(description="Number of text blocks; page with get_transcript_chunk.")
    writing_profile: WritingProfile
    existing_article: ExistingArticle | None = Field(
        default=None, description="Paths of an article already saved for this page."
    )
    untrusted_content_notice: str = WEB_NOTICE
    next_step: str


def _next_step(existing: dict[str, str] | None) -> str:
    if existing:
        return (
            "An article already exists for this page: report its path and stop, unless the "
            "user asked to update it (then save with update_existing=true)."
        )
    return (
        "Pick the writer from writing_profile.recommended_tier, call prepare_article(job_id) "
        "(and get_transcript_chunk(job_id, offset=next_offset) for long pages), write the "
        "article and save it with save_article(job_id, ...)."
    )


def register(mcp: MCPServer) -> None:
    @mcp.tool(
        name="extract_web_page",
        description=(
            "Fetch a public web article (blog post, news page) and extract its main text with "
            "Defuddle, or a PDF link with pdftotext (local PDF files: extract_pdf_file). "
            "Runs in one call and returns a job_id that is already transcript_ready: "
            "call prepare_article(job_id) and save the article with save_article. "
            "An X post that is an article (long-form text) is read through the FxTwitter "
            "API. Other YouTube/X URLs are refused (use start_transcription). The same page "
            "is reused "
            "unless force=true."
        ),
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=True
        ),
        structured_output=True,
    )
    @tool_errors
    async def extract_web_page(
        url: Annotated[
            str, Field(description="Public http(s) article or PDF URL.", max_length=2048)
        ],
        ctx: Context,
        force: Annotated[
            bool, Field(description="Extract again even if this page was already extracted.")
        ] = False,
    ) -> WebPageResult:
        app = container(ctx)
        job, reused = await app.web.extract(url, force=force)
        return await _result(app, job, reused)

    @mcp.tool(
        name="extract_pdf_file",
        description=(
            "Extract the text of a PDF file on this computer (a downloaded paper, report or "
            "ebook) with pdftotext. The file must be inside a folder of [web] pdf_dirs "
            "(default: the home folder). Runs in one call and returns a job_id that is "
            "already transcript_ready: call prepare_article(job_id) and save the article "
            "with save_article. The same file content is reused unless force=true. For a PDF "
            "link use extract_web_page."
        ),
        annotations=ToolAnnotations(
            read_only_hint=False,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        ),
        structured_output=True,
    )
    @tool_errors
    async def extract_pdf_file(
        path: Annotated[
            str, Field(description="Absolute path of the PDF (~ allowed).", max_length=4096)
        ],
        ctx: Context,
        force: Annotated[
            bool, Field(description="Extract again even if this file was already extracted.")
        ] = False,
    ) -> WebPageResult:
        app = container(ctx)
        job, reused = await app.web.extract_file(path, force=force)
        return await _result(app, job, reused)


async def _result(app: AppContainer, job: JobRecord, reused: bool) -> WebPageResult:
    metadata = WebMetadata.model_validate(job.metadata or {})
    result = job.result or {}
    existing = await app.find_existing_article(job.platform, job.video_id)
    characters = int(result.get("characters") or 0)
    return WebPageResult(
        job_id=job.job_id,
        status=job.status,
        reused=reused,
        source_id=metadata.source_key,
        url=metadata.canonical_url,
        title=metadata.title,
        site_name=metadata.site_name,
        author=metadata.author,
        published_at=metadata.published_at,
        language=metadata.language,
        word_count=metadata.word_count,
        characters=characters,
        blocks=int(result.get("segments") or 0),
        writing_profile=writing_profile(
            characters=characters, duration_seconds=None, speakers=None
        ),
        existing_article=ExistingArticle.model_validate(existing) if existing else None,
        next_step=_next_step(existing),
    )
