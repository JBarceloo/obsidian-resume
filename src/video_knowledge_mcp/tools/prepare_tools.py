"""``prepare_article``: what the writer needs before writing, in one call."""

import logging
from typing import Annotated

from mcp.server.mcpserver import Context, MCPServer
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from ..errors import VideoKnowledgeError
from ..guidelines import article_guidelines
from ..writing import WritingProfile, writing_profile
from .common import PREPARE_NOTICE, ExistingArticle, container, tool_errors
from .knowledge_tools import NoteHit
from .transcript_tools import _FULL_TRANSCRIPT_CHAR_LIMIT, JobIdArg, TranscriptPage, _page

logger = logging.getLogger(__name__)

# How much of the text, after the title and description, ranks related notes.
_RELATED_TEXT_CHARS = 2_500


class PrepareArticleResult(BaseModel):
    job_id: str
    source_id: str
    platform: str
    url: str
    title: str | None = None
    creator: str | None = Field(default=None, description="Channel, or author of a web page.")
    published_at: str | None = None
    language: str | None = None
    writing_profile: WritingProfile
    existing_article: ExistingArticle | None = Field(
        default=None, description="Paths of an article already saved for this source."
    )
    guidelines: str | None = Field(
        default=None, description="Writing guidelines; null when include_guidelines=false."
    )
    transcript: TranscriptPage = Field(description="First page of the text, as get_transcript.")
    related_candidates: list[NoteHit] = Field(
        description="Notes ranked from the source title, description and the start of the text; "
        "call find_related_notes again with your own summary and concepts once written."
    )
    existing_topics: list[str] = Field(description="Topic hubs: reuse these names as topics.")
    concept_folders: list[str] = Field(description="Existing topic folders for concept notes.")
    untrusted_content_notice: str = PREPARE_NOTICE
    next_step: str


def register(mcp: MCPServer) -> None:
    @mcp.tool(
        name="prepare_article",
        description=(
            "Everything needed to write the article of a ready job in one call: source "
            "metadata, writing profile, existing article, writing guidelines, the first page "
            "of the text (as get_transcript) and related-note candidates. Replaces "
            "get_article_guidelines + get_transcript + a first find_related_notes."
        ),
        annotations=ToolAnnotations(read_only_hint=True, idempotent_hint=True),
        structured_output=True,
    )
    @tool_errors
    async def prepare_article(
        job_id: JobIdArg,
        ctx: Context,
        include_guidelines: Annotated[
            bool, Field(description="False when the guidelines were already read this session.")
        ] = True,
    ) -> PrepareArticleResult:
        app = container(ctx)
        record, result, _ = app.jobs.transcript_for(job_id, None)
        page = _page(record, result, 0, None, _FULL_TRANSCRIPT_CHAR_LIMIT)
        metadata = record.metadata or {}
        title = metadata.get("title") or record.title
        existing = await app.find_existing_article(record.platform, record.video_id)
        candidates: list[NoteHit] = []
        topics: list[str] = []
        folders: list[str] = []
        try:
            summary = " ".join(
                part
                for part in (metadata.get("description"), page.text[:_RELATED_TEXT_CHARS])
                if part
            )
            hits, _ = app.search.related(
                title=title or record.video_id,
                summary=summary or (title or record.video_id),
                concepts=[],
                limit=app.settings.knowledge.max_related_candidates,
                exclude_paths={v for k, v in (existing or {}).items() if k.endswith("_path")},
            )
            candidates = [NoteHit.of(hit) for hit in hits]
            topics = app.search.existing_topics()
            folders = app.index.folders_under(app.settings.vault.knowledge_dir)
        except VideoKnowledgeError as exc:  # e.g. no vault configured yet
            logger.info("related notes skipped: %s", exc.message)
        return PrepareArticleResult(
            job_id=record.job_id,
            source_id=f"{record.platform}:{record.video_id}",
            platform=record.platform,
            url=record.canonical_url,
            title=title,
            creator=metadata.get("creator") or metadata.get("author"),
            published_at=metadata.get("published_at"),
            language=result.language or metadata.get("language"),
            writing_profile=writing_profile(
                characters=len(result.text),
                duration_seconds=metadata.get("duration_seconds"),
                speakers=(record.result or {}).get("speakers"),
            ),
            existing_article=ExistingArticle.model_validate(existing) if existing else None,
            guidelines=article_guidelines() if include_guidelines else None,
            transcript=page,
            related_candidates=candidates,
            existing_topics=topics,
            concept_folders=folders,
            next_step=(
                "An article already exists: report its path and stop unless the user asked to "
                "update it."
                if existing
                else "Read the rest of the text with get_transcript_chunk(job_id, "
                "offset=next_offset) when transcript.complete is false, write the article, check "
                "relations with find_related_notes(title, summary, concepts) and get_note, then "
                "save_article."
            ),
        )
