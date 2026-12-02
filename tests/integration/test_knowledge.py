"""Knowledge graph: search, related notes, duplicates, proposals, backlinks, concepts."""

import json
from pathlib import Path

import pytest
from mcp.client import Client

from video_knowledge_mcp.container import AppContainer
from video_knowledge_mcp.errors import ErrorCode, VideoKnowledgeError
from video_knowledge_mcp.knowledge.concepts import ConceptDraft
from video_knowledge_mcp.knowledge.index import tokenize
from video_knowledge_mcp.server import build_server
from video_knowledge_mcp.settings import Settings
from video_knowledge_mcp.vault import frontmatter

from .test_articles import _concept, _draft, _relation, _seed

CONCEPT = "02 - Knowledge/AI/Agent Memory.md"
DEFINITION = (
    "## Definición\n\nCapacidad de un agente para conservar información entre sesiones y "
    "recuperarla cuando la necesita.\n\n## Cómo funciona\n\nSe combina memoria episódica y "
    "semántica con filtros de relevancia.\n"
)


def _write(vault: Path, rel: str, text: str) -> None:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def notes(vault: Path) -> Path:
    _concept(vault)
    _write(
        vault,
        "02 - Knowledge/AI/Retrieval-Augmented Generation.md",
        "---\ntype: concept\ntitle: Retrieval-Augmented Generation\naliases: [RAG]\n"
        "concepts: [Agent Memory, Embeddings]\ntags: [knowledge/concept, ai]\n---\n"
        "# RAG\n\nRecupera documentos con embeddings antes de generar una respuesta.\n",
    )
    _write(
        vault,
        "Proyectos/Huerto.md",
        "---\ntags: [personal]\n---\n# Huerto\n\nTomates, riego por goteo y compost.\n",
    )
    _write(
        vault,
        "01 - Sources/Transcripts/Old - Transcript.md",
        "---\ntype: video-transcript\n---\nagent memory agent memory agent memory\n",
    )
    _write(vault, ".obsidian/workspace.md", "agent memory")
    return vault


@pytest.fixture
async def app(settings: Settings, notes: Path):
    _seed(settings)
    container = AppContainer(settings)
    await container.startup()
    yield container
    await container.shutdown()


def test_tokenize() -> None:
    assert tokenize("Los Agentes y la Memoria persistente!") == ["agente", "memoria", "persistente"]
    assert tokenize("The agents' memories") == ["agent", "memory"]


# ---------------------------------------------------------------- search
async def test_search_ranks_and_filters(app: AppContainer) -> None:
    hits = app.search.search("agent memory")
    assert hits[0].record.path == CONCEPT
    assert "title or alias matches the query" in hits[0].reasons
    assert all(not h.record.path.startswith(".obsidian") for h in hits)
    assert app.search.search("embeddings")[0].record.path.endswith("Generation.md")
    assert app.search.search("rag")[0].record.path.endswith("Generation.md")  # alias
    assert [h.record.path for h in app.search.search("tomates", tags=["personal"])] == [
        "Proyectos/Huerto.md"
    ]
    assert app.search.search("tomates", folders=["02 - Knowledge"]) == []
    assert {
        h.record.path for h in app.search.search("memory", note_types=["video-transcript"])
    } == {"01 - Sources/Transcripts/Old - Transcript.md"}
    snippet = app.search.search("riego")[0].snippet
    assert "riego por goteo" in snippet


async def test_related_notes_and_concept_matches(app: AppContainer) -> None:
    hits, concept_notes = app.search.related(
        title="Memoria de agentes",
        summary="Cómo un agente conserva memoria y usa embeddings para recuperar contexto.",
        concepts=["Agent Memory", "Context Window"],
        limit=5,
    )
    paths = [h.record.path for h in hits]
    assert paths[0] == CONCEPT
    assert "note for concept 'Agent Memory'" in hits[0].reasons
    rag = next(h for h in hits if h.record.path.endswith("Generation.md"))
    assert "shares concepts: Agent Memory" in rag.reasons
    assert "01 - Sources/Transcripts/Old - Transcript.md" not in paths  # evidence, not knowledge
    assert "Proyectos/Huerto.md" not in paths
    assert concept_notes == {"Agent Memory": [CONCEPT], "Context Window": []}


async def test_duplicates(app: AppContainer) -> None:
    exact = app.search.duplicates(
        title="memoria de AGENTES", aliases=[], concepts=[], threshold=0.86
    )
    assert [(d.record.path, d.kind) for d in exact] == [(CONCEPT, "exact_name")]
    similar = app.search.duplicates(title="Agent Memories", aliases=[], concepts=[], threshold=0.86)
    assert similar[0].record.path == CONCEPT
    assert similar[0].kind == "similar_name"
    assert app.search.duplicates(title="Compostaje", aliases=[], concepts=[], threshold=0.86) == []


# --------------------------------------------------- backlinks on save
async def test_backlink_policy_on_save(app: AppContainer, vault: Path) -> None:
    rag = "02 - Knowledge/AI/Retrieval-Augmented Generation.md"
    relations = [
        _relation(),  # extends, 0.9 → automatic backlink
        _relation(target=rag, type="supports", confidence=0.75),  # linked, backlink proposed
        _relation(
            target=rag,
            type="contradicts",
            confidence=0.95,
            target_claim="RAG basta para la memoria.",
            source_claim="Hace falta memoria persistente además de RAG.",
            contradiction_kind="real",
        ),
    ]
    rag_before = (vault / rag).read_text(encoding="utf-8")
    outcome = await app.articles.save(_draft(relations=relations))
    assert [c.note_path for c in outcome.applied_backlinks] == [CONCEPT]
    assert (vault / rag).read_text(encoding="utf-8") == rag_before  # untouched
    proposal = outcome.proposal
    assert proposal is not None
    reasons = {c.relation_type: c.reason for c in proposal.changes}
    assert "below the backlink threshold" in reasons["supports"]
    assert "always need review" in reasons["contradicts"]
    props, _, _ = frontmatter.split((vault / outcome.article_path).read_text(encoding="utf-8"))
    assert props["review_status"] == "pending"
    assert props["supports"] == ["[[Retrieval-Augmented Generation]]"]
    assert props["has_contradictions"] is True

    # Approving the proposal appends the backlinks once and marks the article reviewed.
    applied = await app.graph.apply(proposal.proposal_id, approved=True)
    assert applied.status == "applied"
    rag_text = (vault / rag).read_text(encoding="utf-8")
    assert rag_text.startswith(rag_before.rstrip("\n"))
    assert rag_text.count("## Vídeos y documentos relacionados") == 1
    assert "`supports`" in rag_text
    assert "`contradicts`" in rag_text  # one line per relation type, never duplicated
    props, _, _ = frontmatter.split((vault / outcome.article_path).read_text(encoding="utf-8"))
    assert props["review_status"] == "reviewed"

    # Re-applying is a no-op.
    again = await app.graph.apply(proposal.proposal_id, approved=True)
    assert again.status == "applied"
    assert (vault / rag).read_text(encoding="utf-8") == rag_text

    # The server's own edits do not count as manual edits: an update still replaces in place.
    updated = await app.articles.save(_draft(relations=[_relation()], update_existing=True))
    assert updated.status == "updated"
    assert updated.article_path == outcome.article_path
    concept_text = (vault / CONCEPT).read_text(encoding="utf-8")
    assert concept_text.count("- [[2026-11-30 - Memoria de agentes episódica y semántica]]") == 1


async def test_require_approval_makes_everything_a_proposal(
    settings: Settings, notes: Path
) -> None:
    settings.knowledge.require_approval_for_existing_note_edits = True
    _seed(settings)
    app = AppContainer(settings)
    await app.startup()
    try:
        before = (notes / CONCEPT).read_text(encoding="utf-8")
        outcome = await app.articles.save(_draft(relations=[_relation()]))
        assert outcome.applied_backlinks == []
        assert outcome.proposal is not None
        assert (notes / CONCEPT).read_text(encoding="utf-8") == before
        rejected = await app.graph.apply(outcome.proposal.proposal_id, approved=False)
        assert rejected.status == "rejected"
        assert (notes / CONCEPT).read_text(encoding="utf-8") == before
    finally:
        await app.shutdown()


async def test_backlinks_disabled(app: AppContainer, vault: Path) -> None:
    before = (vault / CONCEPT).read_text(encoding="utf-8")
    outcome = await app.articles.save(_draft(relations=[_relation()], backlinks=False))
    assert outcome.applied_backlinks == []
    assert outcome.proposal is None
    assert (vault / CONCEPT).read_text(encoding="utf-8") == before


# ------------------------------------------------------------- proposals
async def test_propose_and_apply_for_existing_note(app: AppContainer, vault: Path) -> None:
    rag = "02 - Knowledge/AI/Retrieval-Augmented Generation.md"
    before = {p: (vault / p).read_text(encoding="utf-8") for p in (CONCEPT, rag)}
    proposal, rejected = app.graph.propose(
        rag,
        [
            _relation(type="prerequisite_for"),
            _relation(target=rag),  # self relation
            _relation(target="No existe"),
        ],
        backlinks=True,
    )
    assert proposal is not None
    assert {r.target for r in rejected} == {rag, "No existe"}
    assert {(p, (vault / p).read_text(encoding="utf-8")) for p in before} == set(before.items())
    assert [(c.kind, c.note_path) for c in proposal.changes] == [
        ("relation", rag),
        ("backlink", CONCEPT),
    ]
    stored = app.graph.list_proposals(status="pending")
    assert proposal.proposal_id in {p.proposal_id for p in stored}

    result = await app.graph.apply(proposal.proposal_id, approved=True, change_ids=["c2"])
    assert result.status == "partially_applied"
    assert (vault / rag).read_text(encoding="utf-8") == before[rag]
    concept_text = (vault / CONCEPT).read_text(encoding="utf-8")
    assert concept_text.endswith(
        "## Vídeos y documentos relacionados\n\n- [[Retrieval-Augmented Generation]] — "
        "`prerequisite_for`: El vídeo amplía la nota con la distinción entre memoria episódica "
        "y memoria semántica.\n"
    )
    result = await app.graph.apply(proposal.proposal_id, approved=True)
    assert result.status == "applied"
    rag_text = (vault / rag).read_text(encoding="utf-8")
    assert rag_text.startswith(before[rag].rstrip("\n"))
    assert (
        "## Relaciones con mi conocimiento\n\n- [[Agent Memory]] — `prerequisite_for`" in rag_text
    )

    with pytest.raises(VideoKnowledgeError) as exc_info:
        await app.graph.apply("prop_missing", approved=True)
    assert exc_info.value.code == ErrorCode.PROPOSAL_NOT_FOUND


async def test_apply_reports_missing_target(app: AppContainer, vault: Path) -> None:
    proposal, _ = app.graph.propose(
        CONCEPT, [_relation(target="Proyectos/Huerto.md")], backlinks=True
    )
    (vault / "Proyectos" / "Huerto.md").unlink()
    result = await app.graph.apply(proposal.proposal_id, approved=True)
    statuses = {c.kind: (c.status, c.detail) for c in result.changes}
    assert statuses["relation"][0] == "applied"
    assert statuses["backlink"][0] == "failed"
    assert "note_not_found" in statuses["backlink"][1]
    assert result.status == "partially_applied"


async def test_apply_retries_after_concurrent_edit(
    app: AppContainer, vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proposal, _ = app.graph.propose(
        CONCEPT, [_relation(target="Proyectos/Huerto.md")], backlinks=False
    )
    original = app.vault.read_note
    calls = {"n": 0}

    def racing_read(rel: str):
        note = original(rel)
        calls["n"] += 1
        if calls["n"] == 1:  # the user edits the note right after the server read it
            (vault / rel).write_text(note.text + "\nEdición del usuario.\n", encoding="utf-8")
        return note

    monkeypatch.setattr(app.vault, "read_note", racing_read)
    result = await app.graph.apply(proposal.proposal_id, approved=True)
    assert result.changes[0].status == "applied"
    text = (vault / CONCEPT).read_text(encoding="utf-8")
    assert "Edición del usuario." in text  # the user's edit survived
    assert "[[Huerto]] — `extends`" in text


# -------------------------------------------------------------- concepts
async def test_create_concept_note_with_provenance(app: AppContainer, vault: Path) -> None:
    article = await app.articles.save(_draft())
    outcome = await app.concepts.create(
        ConceptDraft(
            title="Memoria episódica",
            content=DEFINITION,
            aliases=["Episodic memory"],
            source_paths=[article.article_path],
            related=[CONCEPT],
            folder="AI",
            confidence=0.9,
        )
    )
    assert outcome.status == "created"
    assert outcome.path == "02 - Knowledge/AI/Memoria episódica.md"
    props, body, _ = frontmatter.split((vault / outcome.path).read_text(encoding="utf-8"))
    assert props["type"] == "concept"
    assert props["sources"] == ["[[2026-11-30 - Memoria de agentes episódica y semántica]]"]
    assert props["related_notes"] == ["[[Agent Memory]]"]
    assert props["aliases"] == ["Episodic memory"]
    assert body.startswith("\n# Memoria episódica\n\n## Definición")
    assert body.endswith(
        "## Fuentes\n\n- [[2026-11-30 - Memoria de agentes episódica y semántica]]\n"
    )


async def test_concept_note_guards(app: AppContainer, vault: Path) -> None:
    source = [CONCEPT]
    with pytest.raises(VideoKnowledgeError) as exc_info:
        await app.concepts.create(
            ConceptDraft("memoria de agentes", DEFINITION, source_paths=source, confidence=1)
        )
    assert exc_info.value.code == ErrorCode.DUPLICATE_DETECTED

    similar = await app.concepts.create(
        ConceptDraft("Agent Memories", DEFINITION, source_paths=source, confidence=1)
    )
    assert similar.status == "proposed"
    assert "similar notes exist" in (similar.reason or "")
    assert not (vault / similar.path).exists()
    applied = await app.graph.apply(similar.proposal.proposal_id, approved=True)
    assert applied.status == "applied"
    assert (vault / similar.path).is_file()

    weak = await app.concepts.create(
        ConceptDraft("Compostaje doméstico", DEFINITION, source_paths=source, confidence=0.5)
    )
    assert weak.status == "proposed"
    assert "below the concept-note threshold" in (weak.reason or "")

    with pytest.raises(VideoKnowledgeError, match="does not exist"):
        await app.concepts.create(
            ConceptDraft("Otro concepto", DEFINITION, source_paths=["Nada.md"], confidence=1)
        )
    with pytest.raises(VideoKnowledgeError, match="characters"):
        await app.concepts.create(
            ConceptDraft("Otro concepto", "Corto.", source_paths=source, confidence=1)
        )
    escaped = await app.concepts.create(
        ConceptDraft(
            "Concepto seguro", DEFINITION, source_paths=source, folder="../../etc", confidence=1
        )
    )
    assert escaped.path == "02 - Knowledge/etc/Concepto seguro.md"


# ----------------------------------------------------- related documents
async def test_related_documents_both_directions(app: AppContainer) -> None:
    outcome = await app.articles.save(_draft(relations=[_relation()]))
    article = app.graph.related_documents(outcome.article_path)
    assert [(d.direction, d.relation_type, d.path) for d in article] == [
        ("outgoing", "extends", CONCEPT)
    ]
    assert article[0].justification and "memoria episódica" in article[0].justification
    concept = app.graph.related_documents(CONCEPT)
    assert [(d.direction, d.relation_type, d.path) for d in concept] == [
        ("incoming", "extends", outcome.article_path)
    ]
    assert app.graph.related_documents(CONCEPT, relation_types=["supports"]) == []
    with_links = app.graph.related_documents(outcome.article_path, include_links=True)
    assert ("links_to", outcome.transcript_path) in {(d.direction, d.path) for d in with_links}


# ------------------------------------------------------------------- MCP
async def test_mcp_knowledge_tools(settings: Settings, notes: Path) -> None:
    async with Client(build_server(settings)) as client:
        names = {tool.name for tool in (await client.list_tools()).tools}
        assert {
            "search_vault",
            "get_note",
            "find_related_notes",
            "find_duplicate_notes",
            "propose_graph_changes",
            "apply_graph_changes",
            "list_graph_proposals",
            "create_concept_note",
            "get_related_documents",
        } <= names
        found = await client.call_tool("search_vault", {"query": "embeddings"})
        assert found.structured_content["results"][0]["path"].endswith("Generation.md")

        _write(notes, "Fechas.md", "---\ncreated: 2026-01-02\n---\n" + "texto " * 200)
        note = await client.call_tool("get_note", {"path": "Fechas.md", "max_chars": 500})
        data = note.structured_content
        assert data["properties"] == {"created": "2026-01-02"}
        assert data["next_offset"] == 500
        assert data["notice"]

        related = await client.call_tool(
            "find_related_notes",
            {"title": "Memoria", "summary": "memoria de agentes", "concepts": ["Agent Memory"]},
        )
        assert related.structured_content["concept_notes"] == {"Agent Memory": [CONCEPT]}
        assert "AI" in related.structured_content["concept_folders"]

        proposed = await client.call_tool(
            "propose_graph_changes",
            {
                "source_note": "Proyectos/Huerto.md",
                "relations": [_relation().model_dump(exclude_none=True)],
            },
        )
        proposal_id = proposed.structured_content["proposal"]["proposal_id"]
        applied = await client.call_tool(
            "apply_graph_changes", {"proposal_id": proposal_id, "approved": True}
        )
        assert applied.structured_content["proposal"]["status"] == "applied"
        docs = await client.call_tool("get_related_documents", {"path": "Proyectos/Huerto.md"})
        assert docs.structured_content["documents"][0]["relation_type"] == "extends"

        escape = await client.call_tool("get_note", {"path": "../outside.md"})
        assert escape.is_error
        payload = json.loads(escape.content[0].text[escape.content[0].text.index("{") :])
        assert payload["error"]["code"] == "path_rejected"
