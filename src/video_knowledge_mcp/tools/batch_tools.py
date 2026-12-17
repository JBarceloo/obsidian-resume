"""``start_batch``: several URLs at once, one job per source."""

from typing import Annotated, Any, Literal

from mcp.server.mcpserver import Context, MCPServer
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from ..batch import MAX_BATCH_URLS, start_batch
from .common import ExistingArticle, container, tool_errors


class BatchItemOut(BaseModel):
    url: str
    kind: Literal["video", "web", "unknown"]
    status: str = Field(description="Job status, 'existing' (article saved) or 'error'.")
    job_id: str | None = None
    title: str | None = None
    existing_article: ExistingArticle | None = None
    error: dict[str, Any] | None = None


class BatchResult(BaseModel):
    items: list[BatchItemOut]
    counts: dict[str, int]
    next_step: str


def register(mcp: MCPServer) -> None:
    @mcp.tool(
        name="start_batch",
        description=(
            f"Start up to {MAX_BATCH_URLS} sources at once (YouTube/X videos, web articles, X "
            "Articles): video jobs start in the background, pages are extracted right away, and "
            "sources that already have an article are reported, not restarted. One failing URL "
            "never stops the others. Then write one article per job."
        ),
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=True
        ),
        structured_output=True,
    )
    @tool_errors
    async def start_batch_tool(
        urls: Annotated[
            list[Annotated[str, Field(min_length=1, max_length=2048)]],
            Field(min_length=1, max_length=MAX_BATCH_URLS, description="URLs pasted by the user."),
        ],
        ctx: Context,
        strategy: Literal["auto", "captions", "provider", "local"] | None = None,
    ) -> BatchResult:
        outcome = await start_batch(container(ctx), urls, strategy=strategy)
        return BatchResult(
            items=[BatchItemOut(**vars(item)) for item in outcome.items],
            counts=outcome.counts,
            next_step=(
                "For each item with a job_id and no existing article: wait with "
                "get_job_status(job_id, wait_seconds=25) until transcript_ready (web jobs already "
                "are), then prepare_article, write and save_article, one article at a time so "
                "later articles can relate to earlier ones. Report errors and existing articles "
                "as they are."
            ),
        )
