"""Vault and knowledge-graph tools: search, notes, related, duplicates, proposals, concepts."""

from datetime import date, datetime
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import Context, MCPServer
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from ..knowledge.concepts import MIN_CONTENT_CHARS as MIN_CONCEPT_CHARS
from ..knowledge.concepts import ConceptDraft
from ..knowledge.graph import Proposal, RelatedDocument
from ..knowledge.index import NoteRecord
from ..knowledge.relations import RELATION_TYPES, RejectedRelation, RelationInput, RelationType
from ..knowledge.search import DuplicateCandidate, SearchHit
from .common import (
    NOTE_NOTICE,
    container,
    require_text,
    tool_errors,
    untrusted_block,
)

ShortText = Annotated[str, Field(min_length=1, max_length=200)]
PathArg = Annotated[
    str,
    Field(
        min_length=1,
        max_length=500,
        description="Vault-relative note path, e.g. 'Knowledge/AI/Agent Memory.md'.",
    ),
]


def jsonable(value: Any) -> Any:
    if isinstance(value, date | datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, list | tuple | set):
        return [jsonable(v) for v in value]
    if value is None or isinstance(value, str | int | float | bool):
        return value
    return str(value)


class NoteHit(BaseModel):
    path: str
    title: str
    type: str | None = None
    tags: list[str] = Field(default_factory=list)
    score: float
    reasons: list[str] = Field(default_factory=list)
    snippet: str = ""

    @classmethod
    def of(cls, hit: SearchHit) -> "NoteHit":
        record = hit.record
        return cls(
            path=record.path,
            title=record.title,
            type=record.note_type,
            tags=record.tags,
            score=round(hit.score, 3),
            reasons=hit.reasons,
            snippet=untrusted_block(hit.snippet, "note_snippet") if hit.snippet else "",
        )


class SearchResult(BaseModel):
    results: list[NoteHit]
    notice: str = NOTE_NOTICE


class NoteResult(BaseModel):
    path: str
    title: str
    type: str | None = None
    aliases: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    properties: dict[str, Any] = Field(default_factory=dict)
    frontmatter_valid: bool
    headings: list[str] = Field(default_factory=list)
    links: list[str] = Field(default_factory=list)
    linked_from: list[str] = Field(default_factory=list)
    body: str
    offset: int
    total_chars: int
    next_offset: int | None = None
    notice: str = NOTE_NOTICE


class DuplicateHit(BaseModel):
    path: str
    title: str
    type: str | None = None
    kind: str
    similarity: float
    matched_name: str

    @classmethod
    def of(cls, candidate: DuplicateCandidate) -> "DuplicateHit":
        return cls(
            path=candidate.record.path,
            title=candidate.record.title,
            type=candidate.record.note_type,
            kind=candidate.kind,
            similarity=candidate.similarity,
            matched_name=candidate.matched,
        )


class RelatedResult(BaseModel):
    candidates: list[NoteHit]
    concept_notes: dict[str, list[str]] = Field(
        description="Concept → paths of notes named after it (empty: no note yet)."
    )
    concepts_without_note: list[str]
    concept_folders: list[str] = Field(description="Existing topic folders for concept notes.")
    existing_topics: list[str] = Field(
        default_factory=list, description="Topic hubs in the vault: reuse these names as topics."
    )
    notice: str = NOTE_NOTICE
    next_step: str


class DuplicatesResult(BaseModel):
    candidates: list[DuplicateHit]
    recommendation: str


class ProposalResult(BaseModel):
    proposal: Proposal | None
    rejected_relations: list[RejectedRelation] = Field(default_factory=list)
    next_step: str


class ProposalList(BaseModel):
    proposals: list[Proposal]


class ConceptResult(BaseModel):
    status: Literal["created", "proposed"]
    path: str
    link: str
    reason: str | None = None
    proposal_id: str | None = None
    duplicates: list[DuplicateHit] = Field(default_factory=list)
    created_topics: list[str] = Field(default_factory=list)
    next_step: str


class RelatedDocumentsResult(BaseModel):
    path: str
    documents: list[RelatedDocument]


def _proposal_next_step(proposal: Proposal) -> str:
    pending = [c for c in proposal.changes if c.status in ("pending", "failed")]
    if not pending:
        return "Report the applied changes to the user."
    return (
        "Show the proposal to the user. Apply it only if they approve: "
        f"apply_graph_changes(proposal_id='{proposal.proposal_id}', approved=true)."
    )


def register(mcp: MCPServer) -> None:
    @mcp.tool(
        name="search_vault",
        description=(
            "Full-text (BM25) and metadata search over the Obsidian vault: titles, aliases, "
            "tags, headings, concepts and body. Returns candidate notes with snippets and the "
            "reasons they matched."
        ),
        annotations=ToolAnnotations(read_only_hint=True, idempotent_hint=True),
        structured_output=True,
    )
    @tool_errors
    async def search_vault(
        query: Annotated[str, Field(min_length=1, max_length=500)],
        ctx: Context,
        folders: Annotated[list[ShortText], Field(max_length=10)] = [],  # noqa: B006
        tags: Annotated[list[ShortText], Field(max_length=10)] = [],  # noqa: B006
        types: Annotated[
            list[ShortText],
            Field(max_length=10, description="Note types, e.g. concept, video-article, note."),
        ] = [],  # noqa: B006
        limit: Annotated[int, Field(ge=1, le=50)] = 10,
    ) -> SearchResult:
        app = container(ctx)
        hits = app.search.search(query, folders=folders, tags=tags, note_types=types, limit=limit)
        return SearchResult(results=[NoteHit.of(h) for h in hits])

    @mcp.tool(
        name="get_note",
        description=(
            "Read one note: frontmatter, headings, links, notes linking to it and the body "
            "(paginated with offset/max_chars)."
        ),
        annotations=ToolAnnotations(read_only_hint=True, idempotent_hint=True),
        structured_output=True,
    )
    @tool_errors
    async def get_note(
        path: PathArg,
        ctx: Context,
        offset: Annotated[int, Field(ge=0)] = 0,
        max_chars: Annotated[int, Field(ge=500, le=60_000)] = 20_000,
    ) -> NoteResult:
        app = container(ctx)
        note = app.vault.read_note(path)
        app.index.refresh()
        record: NoteRecord | None = app.index.get(note.path)
        body = note.body
        end = min(len(body), offset + max_chars)
        return NoteResult(
            path=note.path,
            title=record.title if record else note.stem,
            type=record.note_type if record else None,
            aliases=record.aliases if record else [],
            tags=record.tags if record else [],
            properties=jsonable(note.properties),
            frontmatter_valid=note.frontmatter_valid,
            headings=record.headings if record else [],
            links=list(dict.fromkeys(record.links))[:200] if record else [],
            linked_from=[r.path for r in app.index.inbound_links(note.path)][:100],
            body=body[offset:end],
            offset=offset,
            total_chars=len(body),
            next_offset=end if end < len(body) else None,
        )

    @mcp.tool(
        name="find_related_notes",
        description=(
            "Rank existing notes related to a new document (by text, concept names, shared "
            "concepts and mentions) and map each concept to an existing note if there is one. "
            "Candidates are suggestions: read them with get_note and keep only relations you "
            "can justify semantically."
        ),
        annotations=ToolAnnotations(read_only_hint=True, idempotent_hint=True),
        structured_output=True,
    )
    @tool_errors
    async def find_related_notes(
        title: Annotated[str, Field(min_length=1, max_length=300)],
        summary: Annotated[str, Field(min_length=1, max_length=3000)],
        ctx: Context,
        concepts: Annotated[list[ShortText], Field(max_length=30)] = [],  # noqa: B006
        limit: Annotated[int | None, Field(ge=1, le=50)] = None,
        exclude_paths: Annotated[list[PathArg], Field(max_length=20)] = [],  # noqa: B006
        topics: Annotated[
            list[ShortText], Field(max_length=5, description="Planned topics (sections).")
        ] = [],  # noqa: B006
    ) -> RelatedResult:
        app = container(ctx)
        hits, concept_notes = app.search.related(
            title=title,
            summary=summary,
            concepts=concepts,
            limit=limit or app.settings.knowledge.max_related_candidates,
            exclude_paths=set(exclude_paths),
            topics=topics,
        )
        missing = [c for c, paths in concept_notes.items() if not paths]
        return RelatedResult(
            candidates=[NoteHit.of(h) for h in hits],
            concept_notes=concept_notes,
            concepts_without_note=missing,
            concept_folders=app.index.folders_under(app.settings.vault.knowledge_dir),
            existing_topics=app.search.existing_topics(),
            next_step=(
                "Read the strongest candidates with get_note, then pass justified relations to "
                "save_article. Consider create_concept_note only for important, reusable "
                "concepts without a note."
            ),
        )

    @mcp.tool(
        name="find_duplicate_notes",
        description=(
            "Find notes that may duplicate a note about to be created (exact title/alias, "
            "similar names, same concepts). Never deletes or merges anything."
        ),
        annotations=ToolAnnotations(read_only_hint=True, idempotent_hint=True),
        structured_output=True,
    )
    @tool_errors
    async def find_duplicate_notes(
        title: Annotated[str, Field(min_length=1, max_length=300)],
        ctx: Context,
        aliases: Annotated[list[ShortText], Field(max_length=20)] = [],  # noqa: B006
        concepts: Annotated[list[ShortText], Field(max_length=30)] = [],  # noqa: B006
    ) -> DuplicatesResult:
        app = container(ctx)
        found = app.search.duplicates(
            title=title,
            aliases=aliases,
            concepts=concepts,
            threshold=app.settings.knowledge.duplicate_similarity_threshold,
        )
        if any(d.kind == "exact_name" for d in found):
            recommendation = "A note with this name exists: reuse and link it, do not create one."
        elif found:
            recommendation = (
                "Similar notes exist: read them; if one covers the concept, reuse it. If unsure, "
                "do not create a note (create_concept_note will only propose it)."
            )
        else:
            recommendation = "No duplicates found."
        return DuplicatesResult(
            candidates=[DuplicateHit.of(d) for d in found], recommendation=recommendation
        )

    @mcp.tool(
        name="propose_graph_changes",
        description=(
            "Propose typed, justified relations from an existing note to other notes: lines in "
            "its 'Relaciones con mi conocimiento' section and backlinks in the targets' managed "
            "section. Writes nothing to the vault; returns a proposal to show the user."
        ),
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False),
        structured_output=True,
    )
    @tool_errors
    async def propose_graph_changes(
        source_note: PathArg,
        relations: Annotated[list[RelationInput], Field(min_length=1, max_length=25)],
        ctx: Context,
        backlinks: bool = True,
    ) -> ProposalResult:
        app = container(ctx)
        proposal, rejected = app.graph.propose(source_note, relations, backlinks=backlinks)
        next_step = (
            _proposal_next_step(proposal)
            if proposal
            else "No valid relation to propose; see rejected_relations."
        )
        return ProposalResult(proposal=proposal, rejected_relations=rejected, next_step=next_step)

    @mcp.tool(
        name="apply_graph_changes",
        description=(
            "Apply (approved=true) or reject (approved=false) a stored proposal, optionally only "
            "some change_ids. Idempotent: links already present are not duplicated; edits only "
            "append to server-managed sections and never touch other content."
        ),
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=False, idempotent_hint=True
        ),
        structured_output=True,
    )
    @tool_errors
    async def apply_graph_changes(
        proposal_id: Annotated[str, Field(min_length=1, max_length=64)],
        approved: Annotated[bool, Field(description="Only true if the user approved it.")],
        ctx: Context,
        change_ids: Annotated[list[ShortText], Field(max_length=100)] = [],  # noqa: B006
    ) -> ProposalResult:
        app = container(ctx)
        proposal = await app.graph.apply(
            proposal_id, approved=approved, change_ids=change_ids or None
        )
        failed = [c for c in proposal.changes if c.status == "failed"]
        next_step = (
            "Some changes failed; report them (see detail). Retrying is safe."
            if failed
            else "Report the result to the user."
        )
        return ProposalResult(proposal=proposal, next_step=next_step)

    @mcp.tool(
        name="list_graph_proposals",
        description="List stored graph proposals (default: pending ones), newest first.",
        annotations=ToolAnnotations(read_only_hint=True, idempotent_hint=True),
        structured_output=True,
    )
    @tool_errors
    async def list_graph_proposals(
        ctx: Context,
        status: Literal["pending", "partially_applied", "applied", "rejected", "all"] = "pending",
        source_path: PathArg | None = None,
    ) -> ProposalList:
        app = container(ctx)
        proposals = app.graph.list_proposals(
            status=None if status == "all" else status, source_path=source_path
        )
        return ProposalList(proposals=proposals[:50])

    @mcp.tool(
        name="create_concept_note",
        description=(
            "Create a canonical concept note in the knowledge folder with provenance (sources "
            "must be existing notes). Refuses exact duplicates; when similar notes exist or "
            "confidence is below the configured threshold it only stores a proposal."
        ),
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False),
        structured_output=True,
    )
    @tool_errors
    async def create_concept_note(
        title: Annotated[str, Field(min_length=2, max_length=150)],
        content: Annotated[
            str,
            Field(
                min_length=MIN_CONCEPT_CHARS,
                max_length=60_000,
                description="Body without frontmatter/H1: Definición, Cómo funciona, Variantes "
                "y enfoques, Ventajas y limitaciones… only with information from the sources. "
                f"At least {MIN_CONCEPT_CHARS} characters.",
            ),
        ],
        source_paths: Annotated[
            list[PathArg],
            Field(min_length=1, max_length=20, description="Existing notes backing the concept."),
        ],
        confidence: Annotated[
            float,
            Field(ge=0, le=1, description="Confidence that the concept is important and reusable."),
        ],
        ctx: Context,
        aliases: Annotated[list[ShortText], Field(max_length=20)] = [],  # noqa: B006
        related: Annotated[list[PathArg], Field(max_length=20)] = [],  # noqa: B006
        folder: Annotated[
            str | None,
            Field(max_length=150, description="Topic subfolder of the knowledge folder, e.g. AI."),
        ] = None,
        tags: Annotated[list[ShortText], Field(max_length=10)] = [],  # noqa: B006
    ) -> ConceptResult:
        title = require_text(title, "title", 2)
        require_text(content, "content", MIN_CONCEPT_CHARS)
        app = container(ctx)
        outcome = await app.concepts.create(
            ConceptDraft(
                title=title,
                content=content,
                aliases=aliases,
                source_paths=source_paths,
                related=related,
                folder=folder,
                tags=tags,
                confidence=confidence,
            )
        )
        if outcome.status == "created":
            next_step = "Report the new concept note path to the user."
        else:
            next_step = (
                "Not created: show the reason and similar notes to the user. Create it only if "
                f"they approve: apply_graph_changes(proposal_id='{outcome.proposal.proposal_id}', "
                "approved=true)."
                if outcome.proposal
                else "Not created."
            )
        return ConceptResult(
            status=outcome.status,
            path=outcome.path,
            link=outcome.link,
            reason=outcome.reason,
            proposal_id=outcome.proposal.proposal_id if outcome.proposal else None,
            duplicates=[DuplicateHit.of(d) for d in outcome.duplicates],
            created_topics=outcome.created_topics,
            next_step=next_step,
        )

    @mcp.tool(
        name="get_related_documents",
        description=(
            "Relations recorded for a note, in both directions: typed frontmatter properties, "
            "relation lines and managed backlink sections; optionally plain wikilinks too. "
            "Relation types: " + ", ".join(RELATION_TYPES) + "."
        ),
        annotations=ToolAnnotations(read_only_hint=True, idempotent_hint=True),
        structured_output=True,
    )
    @tool_errors
    async def get_related_documents(
        path: PathArg,
        ctx: Context,
        relation_types: Annotated[list[RelationType], Field(max_length=9)] = [],  # noqa: B006
        include_links: bool = False,
    ) -> RelatedDocumentsResult:
        app = container(ctx)
        documents = app.graph.related_documents(
            path, relation_types=list(relation_types) or None, include_links=include_links
        )
        return RelatedDocumentsResult(path=path, documents=documents)
