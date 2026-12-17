"""Read-side tools: the notes of a topic, and synthesis notes built from several notes."""

from typing import Annotated, Literal

from mcp.server.mcpserver import Context, MCPServer
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from ..knowledge.synthesis import MIN_CONTENT_CHARS, MIN_SOURCES, SynthesisDraft
from .common import NOTE_NOTICE, container, require_text, tool_errors
from .knowledge_tools import PathArg, ShortText


class TopicNoteHit(BaseModel):
    path: str
    title: str
    type: str | None
    summary: str | None = None
    date: str | None = None


class TopicNotesResult(BaseModel):
    hub: str
    notes: list[TopicNoteHit]
    notice: str = NOTE_NOTICE
    next_step: str


class SynthesisResult(BaseModel):
    status: Literal["created", "updated"]
    path: str
    link: str
    sources: list[str]
    topics: list[str]
    created_topics: list[str]
    warnings: list[str]
    next_step: str


def register(mcp: MCPServer) -> None:
    @mcp.tool(
        name="list_topic_notes",
        description=(
            "List every note of a topic (articles, concepts, syntheses whose `topics` property "
            "links the topic hub) with type, summary and date. Use it to answer questions about "
            "a topic or to gather the notes for a synthesis."
        ),
        annotations=ToolAnnotations(read_only_hint=True, idempotent_hint=True),
        structured_output=True,
    )
    @tool_errors
    async def list_topic_notes(
        topic: Annotated[
            str, Field(min_length=1, max_length=200, description="Topic hub name, alias or link.")
        ],
        ctx: Context,
    ) -> TopicNotesResult:
        app = container(ctx)
        hub, notes = app.synthesis.topic_notes(topic)
        return TopicNotesResult(
            hub=hub,
            notes=[TopicNoteHit(**vars(note)) for note in notes],
            next_step=(
                "Read the notes you need with get_note before answering; cite them as wikilinks "
                "and say what the vault does not cover."
            ),
        )

    @mcp.tool(
        name="save_synthesis_note",
        description=(
            "Save a synthesis note (Syntheses/<title>.md, type synthesis) that combines at least "
            "two existing notes. Sources must be articles, concepts or other notes, never "
            "transcripts or page sources. Refuses an existing synthesis unless "
            "update_existing=true."
        ),
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False),
        structured_output=True,
    )
    @tool_errors
    async def save_synthesis_note(
        title: Annotated[str, Field(min_length=2, max_length=150)],
        content: Annotated[
            str,
            Field(
                min_length=MIN_CONTENT_CHARS,
                max_length=60_000,
                description="Body in Spanish without frontmatter or H1: what the notes agree "
                "on, where they differ, open questions. Only information from the sources. "
                f"At least {MIN_CONTENT_CHARS} characters.",
            ),
        ],
        source_paths: Annotated[
            list[PathArg],
            Field(
                min_length=MIN_SOURCES,
                max_length=50,
                description=f"Existing notes the synthesis uses (at least {MIN_SOURCES}).",
            ),
        ],
        draft_model: Annotated[str, Field(min_length=1, max_length=100)],
        ctx: Context,
        topics: Annotated[list[ShortText], Field(max_length=3)] = [],  # noqa: B006
        question: Annotated[
            str | None, Field(max_length=500, description="The question the synthesis answers.")
        ] = None,
        update_existing: Annotated[
            bool, Field(description="Replace an existing synthesis with the same title.")
        ] = False,
    ) -> SynthesisResult:
        title = require_text(title, "title", 2)
        require_text(content, "content", MIN_CONTENT_CHARS)
        draft_model = require_text(draft_model, "draft_model", 1)
        app = container(ctx)
        outcome = await app.synthesis.save(
            SynthesisDraft(
                title=title,
                content=content,
                source_paths=source_paths,
                topics=topics,
                draft_model=draft_model,
                question=question,
            ),
            update_existing=update_existing,
        )
        return SynthesisResult(
            status=outcome.status,
            path=outcome.path,
            link=outcome.link,
            sources=outcome.sources,
            topics=outcome.topics,
            created_topics=outcome.created_topics,
            warnings=outcome.warnings,
            next_step="Report the synthesis path, its sources and any warnings to the user.",
        )
