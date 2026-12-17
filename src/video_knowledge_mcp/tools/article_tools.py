"""Article tools: editorial guidelines and saving the article + transcript."""

from typing import Annotated, Literal

from mcp.server.mcpserver import Context, MCPServer
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from ..articles import ArticleDraft, ArticleType
from ..guidelines import article_guidelines
from ..knowledge.graph import Proposal
from ..knowledge.relations import RejectedRelation, RelationInput, ResolvedRelation
from .common import container, require_text, tool_errors

ShortText = Annotated[str, Field(min_length=1, max_length=120)]


class GuidelinesResult(BaseModel):
    guidelines: str


class RelationSummary(BaseModel):
    target: str
    type: str
    confidence: float

    @classmethod
    def of(cls, relation: ResolvedRelation) -> "RelationSummary":
        return cls(target=relation.target_path, type=relation.type, confidence=relation.confidence)


class SaveArticleResult(BaseModel):
    status: Literal["created", "exists", "updated", "revision_created"]
    article_path: str = Field(description="Vault-relative path of the article.")
    transcript_path: str = Field(
        description="Vault-relative path of the source note: the transcript of a video or the "
        "extracted text of a web page."
    )
    article_link: str
    linked_relations: list[RelationSummary] = Field(default_factory=list)
    pending_relations: list[RelationSummary] = Field(
        default_factory=list,
        description="Relations below the link threshold: not linked, stored in the proposal.",
    )
    rejected_relations: list[RejectedRelation] = Field(default_factory=list)
    backlinks_added: list[str] = Field(
        default_factory=list, description="Existing notes that received a backlink."
    )
    proposal: Proposal | None = Field(
        default=None, description="Changes that need the user's review (nothing written yet)."
    )
    unresolved_links: list[str] = Field(default_factory=list)
    created_topics: list[str] = Field(
        default_factory=list, description="Topic hubs created for this article."
    )
    warnings: list[str] = Field(default_factory=list)
    next_step: str


_SAVE_ANNOTATIONS = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=True
)


def register(mcp: MCPServer) -> None:
    @mcp.tool(
        name="get_article_guidelines",
        description=(
            "Editorial rules, article structure, relation types and linking rules for writing "
            "the Spanish article. Call once per session before writing the first article."
        ),
        annotations=ToolAnnotations(read_only_hint=True, idempotent_hint=True),
        structured_output=True,
    )
    @tool_errors
    async def get_article_guidelines() -> GuidelinesResult:
        return GuidelinesResult(guidelines=article_guidelines())

    @mcp.tool(
        name="save_article",
        description=(
            "Save the article you wrote plus the stored source text into the vault, linked to "
            "each other: the transcript of a video job or the extracted text of a web page job "
            "(verbatim, taken from the job, never from you). Validates relations against "
            "existing notes. Idempotent: if an article for the video or page exists, nothing "
            "is written unless update_existing=true; hand-edited articles are never "
            "overwritten (a revision note is created instead). Returns vault-relative paths."
        ),
        annotations=_SAVE_ANNOTATIONS,
        structured_output=True,
    )
    @tool_errors
    async def save_article(
        job_id: Annotated[str, Field(max_length=64, description="Job whose transcript is ready.")],
        title: Annotated[
            str,
            Field(
                min_length=3,
                max_length=200,
                description="Descriptive, non-sensationalist Spanish title of the article.",
            ),
        ],
        article_markdown: Annotated[
            str,
            Field(
                min_length=200,
                max_length=200_000,
                description="Article body in Markdown, without frontmatter, H1, "
                "'Relaciones con mi conocimiento' or 'Fuente' sections.",
            ),
        ],
        summary: Annotated[
            str, Field(min_length=20, max_length=1000, description="Two or three sentences.")
        ],
        draft_model: Annotated[
            str,
            Field(
                min_length=1,
                max_length=100,
                description="Model that wrote the article (e.g. the active agent model).",
            ),
        ],
        ctx: Context,
        concepts: Annotated[
            list[ShortText], Field(max_length=30, description="Key concepts of the article.")
        ] = [],  # noqa: B006 - pydantic copies defaults
        topics: Annotated[
            list[ShortText],
            Field(
                max_length=5,
                description="1-3 broad sections (e.g. AI). Reuse existing_topics from "
                "find_related_notes; each becomes a link to its topic hub.",
            ),
        ] = [],  # noqa: B006
        tags: Annotated[
            list[ShortText], Field(max_length=15, description="Extra tags (no '#').")
        ] = [],  # noqa: B006
        relations: Annotated[
            list[RelationInput],
            Field(max_length=25, description="Typed, justified relations to existing notes."),
        ] = [],  # noqa: B006
        language: Annotated[str, Field(min_length=2, max_length=10)] = "es",
        update_existing: Annotated[
            bool,
            Field(description="Only when the user explicitly asked to update the article."),
        ] = False,
        backlinks: Annotated[
            bool,
            Field(
                description="Append backlinks to related notes when confidence is high (others "
                "become a proposal)."
            ),
        ] = True,
        article_type: Annotated[
            ArticleType | None,
            Field(
                description="Kind of video or article, chosen before writing; it selects the "
                "article template (see get_article_guidelines)."
            ),
        ] = None,
    ) -> SaveArticleResult:
        title = require_text(title, "title", 3)
        require_text(article_markdown, "article_markdown", 200)
        summary = require_text(summary, "summary", 20)
        draft_model = require_text(draft_model, "draft_model", 1)
        app = container(ctx)
        outcome = await app.articles.save(
            ArticleDraft(
                job_id=job_id,
                title=title,
                body=article_markdown,
                summary=summary,
                topics=topics,
                concepts=concepts,
                relations=relations,
                draft_model=draft_model,
                language=language,
                tags=tags,
                update_existing=update_existing,
                backlinks=backlinks,
                article_type=article_type,
            )
        )
        if outcome.status == "exists":
            next_step = "Report the existing article path to the user; nothing was written."
        elif outcome.proposal:
            next_step = (
                "Report the paths and show the pending proposal to the user; apply it with "
                f"apply_graph_changes(proposal_id='{outcome.proposal.proposal_id}', "
                "approved=true) only if they approve."
            )
        elif outcome.unresolved_links:
            next_step = (
                "Create concept notes for the unresolved links that deserve one "
                "(create_concept_note), then report the paths to the user."
            )
        else:
            next_step = "Report the article and transcript paths to the user."
        return SaveArticleResult(
            status=outcome.status,
            article_path=outcome.article_path,
            transcript_path=outcome.transcript_path,
            article_link=outcome.article_link,
            linked_relations=[RelationSummary.of(r) for r in outcome.linked_relations],
            pending_relations=[RelationSummary.of(r) for r in outcome.pending_relations],
            rejected_relations=outcome.rejected_relations,
            backlinks_added=[
                c.note_path for c in outcome.applied_backlinks if c.status == "applied"
            ],
            proposal=outcome.proposal,
            unresolved_links=outcome.unresolved_links,
            created_topics=outcome.created_topics,
            warnings=outcome.warnings,
            next_step=next_step,
        )

    # Kept for clients configured before web pages existed; same behavior.
    mcp.tool(
        name="save_video_article",
        description="Alias of save_article, kept for existing clients. Same arguments and "
        "behavior: saves the article for a video or web page job.",
        annotations=_SAVE_ANNOTATIONS,
        structured_output=True,
    )(save_article)
