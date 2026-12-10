"""Topic hubs: sections that group articles and concepts in the graph."""

from pathlib import Path

import pytest
from mcp.client import Client

from tests.integration.test_articles import _draft, _seed
from video_knowledge_mcp.container import AppContainer
from video_knowledge_mcp.knowledge.concepts import ConceptDraft
from video_knowledge_mcp.server import build_server
from video_knowledge_mcp.settings import Settings
from video_knowledge_mcp.vault import frontmatter

DEFINITION = (
    "## Definición\n\nUna ventana de contexto es la cantidad de texto que un modelo puede "
    "considerar a la vez. El vídeo explica que limita cuánta conversación recuerda el agente "
    "y por qué conviene resumir lo antiguo.\n"
)


def _hub(vault: Path, name: str, aliases: list[str] | None = None) -> None:
    folder = vault / "Topics"
    folder.mkdir(parents=True, exist_ok=True)
    alias_line = f"aliases: [{', '.join(aliases)}]\n" if aliases else ""
    (folder / f"{name}.md").write_text(
        f"---\ntype: topic\ntitle: {name}\n{alias_line}---\n# {name}\n", encoding="utf-8"
    )


def _props(vault: Path, rel: str) -> dict:
    return frontmatter.split((vault / rel).read_text(encoding="utf-8"))[0]


@pytest.fixture
async def app(settings: Settings, vault: Path):
    _seed(settings)
    _seed(settings, "job2", video_id="abcdefghijk")
    container = AppContainer(settings)
    await container.startup()
    yield container
    await container.shutdown()


async def test_new_topic_creates_a_hub_and_the_article_links_it(
    app: AppContainer, vault: Path
) -> None:
    outcome = await app.articles.save(_draft(topics=["AI"]))
    assert _props(vault, outcome.article_path)["topics"] == ["[[AI]]"]
    assert outcome.created_topics == ["Topics/AI.md"]
    hub = (vault / "Topics/AI.md").read_text(encoding="utf-8")
    props, body, _ = frontmatter.split(hub)
    assert props["type"] == "topic"
    assert props["title"] == "AI"
    assert body.count("```base\n") == 3
    assert 'type == "synthesis"' in body
    assert "file.hasLink(this.file)" in body
    assert 'type == "video-article"' in body and 'type == "concept"' in body


async def test_second_article_reuses_the_hub_by_name_or_alias(
    app: AppContainer, vault: Path
) -> None:
    _hub(vault, "Inteligencia artificial", aliases=["IA"])
    first = await app.articles.save(_draft(topics=["inteligencia artificial"]))
    second = await app.articles.save(
        _draft("job2", title="Otro vídeo sobre agentes", topics=["IA"])
    )
    for outcome in (first, second):
        assert _props(vault, outcome.article_path)["topics"] == ["[[Inteligencia artificial]]"]
        assert outcome.created_topics == []
    assert len(list((vault / "Topics").rglob("*.md"))) == 1


async def test_similar_hub_or_non_topic_note_is_not_duplicated(
    app: AppContainer, vault: Path
) -> None:
    _hub(vault, "Agentes de IA")
    concept = vault / "Knowledge" / "General" / "Radio de impacto.md"
    concept.parent.mkdir(parents=True)
    concept.write_text("---\ntype: concept\n---\n# Radio de impacto\n", encoding="utf-8")
    outcome = await app.articles.save(_draft(topics=["Agentes IA", "Radio de impacto"]))
    assert _props(vault, outcome.article_path)["topics"] == ["Agentes IA", "Radio de impacto"]
    assert outcome.created_topics == []
    assert any("Agentes de IA" in w and "Agentes IA" in w for w in outcome.warnings)
    assert any("Radio de impacto" in w and "not a topic hub" in w for w in outcome.warnings)
    assert not (vault / "Topics" / "Agentes IA.md").exists()


async def test_concept_note_links_the_hub_of_its_folder(app: AppContainer, vault: Path) -> None:
    article = await app.articles.save(_draft())
    created = await app.concepts.create(
        ConceptDraft(
            title="Ventana de contexto",
            content=DEFINITION,
            source_paths=[article.article_path],
            folder="AI",
            confidence=0.9,
        )
    )
    assert created.path == "Knowledge/AI/Ventana de contexto.md"
    assert _props(vault, created.path)["topics"] == ["[[AI]]"]
    assert (vault / "Topics/AI.md").is_file()
    assert not (vault / "Knowledge/AI/AI.md").exists()

    general = await app.concepts.create(
        ConceptDraft(
            title="Contexto largo",
            content=DEFINITION,
            source_paths=[article.article_path],
            confidence=0.9,
        )
    )
    assert "topics" not in _props(vault, general.path)
    assert not (vault / "Topics/General.md").exists()


async def test_proposed_concept_does_not_create_a_hub(app: AppContainer, vault: Path) -> None:
    article = await app.articles.save(_draft())
    outcome = await app.concepts.create(
        ConceptDraft(
            title="Ventana de contexto",
            content=DEFINITION,
            source_paths=[article.article_path],
            folder="Machine Learning",
            confidence=0.5,
        )
    )
    assert outcome.status == "proposed"
    assert "topics:\n- Machine Learning\n" in outcome.proposal.changes[0].content
    assert not (vault / "Knowledge" / "Machine Learning").exists()
    assert not (vault / "Topics" / "Machine Learning.md").exists()


async def test_related_notes_report_shared_topics_and_existing_hubs(
    app: AppContainer, vault: Path
) -> None:
    first = await app.articles.save(_draft(topics=["AI"]))
    hits, _ = app.search.related(
        title="Otro vídeo",
        summary="Un tema distinto sin palabras en común.",
        concepts=[],
        topics=["AI"],
        limit=5,
        exclude_paths=set(),
    )
    hit = next(h for h in hits if h.record.path == first.article_path)
    assert "same topic: AI" in hit.reasons
    assert all(h.record.note_type != "topic" for h in hits)
    assert app.search.existing_topics() == ["AI"]


async def test_mcp_find_related_notes_lists_existing_topics(
    settings: Settings, vault: Path
) -> None:
    _hub(vault, "Software Engineering")
    async with Client(build_server(settings)) as client:
        result = await client.call_tool(
            "find_related_notes",
            {"title": "Arquitectura", "summary": "Resumen de prueba suficientemente largo."},
        )
        assert not result.is_error, result.content
        assert result.structured_content["existing_topics"] == ["Software Engineering"]


OLD_ARTICLE = """\
---
type: video-article
title: Artículo antiguo
topics:
- AI
- Data Engineering
concepts: []
---

# Artículo antiguo

Cuerpo sin tocar.
"""


def _old_notes(vault: Path) -> None:
    articles = vault / "Articles"
    articles.mkdir(parents=True)
    (articles / "Old.md").write_text(OLD_ARTICLE, encoding="utf-8")
    for folder in ("AI", "General"):
        path = vault / "Knowledge" / folder / f"Concepto {folder}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"---\ntype: concept\ntitle: Concepto {folder}\n---\n# C\n", "utf-8")


async def test_link_topics_dry_run_writes_nothing(app: AppContainer, vault: Path) -> None:
    from video_knowledge_mcp.knowledge.migrate import link_topics

    _old_notes(vault)
    before = {p: p.read_bytes() for p in vault.rglob("*.md")}
    report = await link_topics(app, dry_run=True)
    assert {p: p.read_bytes() for p in vault.rglob("*.md")} == before
    assert report.changed == [
        "Articles/Old.md",
        "Knowledge/AI/Concepto AI.md",
    ]
    assert report.hubs == ["AI", "Data Engineering"]


async def test_link_topics_rewrites_only_topics_and_is_idempotent(
    app: AppContainer, vault: Path
) -> None:
    from video_knowledge_mcp.knowledge.migrate import link_topics

    _old_notes(vault)
    general = vault / "Knowledge/General/Concepto General.md"
    general_before = general.read_bytes()
    report = await link_topics(app, dry_run=False)
    assert report.hubs == ["AI", "Data Engineering"]
    article = (vault / "Articles/Old.md").read_text(encoding="utf-8")
    assert article == OLD_ARTICLE.replace(
        "topics:\n- AI\n- Data Engineering\n",
        "topics:\n- '[[AI]]'\n- '[[Data Engineering]]'\n",
    )
    assert _props(vault, "Knowledge/AI/Concepto AI.md")["topics"] == ["[[AI]]"]
    assert general.read_bytes() == general_before
    assert (vault / "Topics/Data Engineering.md").is_file()
    again = await link_topics(app, dry_run=False)
    assert again.changed == [] and again.hubs == []


async def test_link_topics_keeps_the_recorded_article_hash_in_sync(
    app: AppContainer, vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from video_knowledge_mcp.knowledge.migrate import link_topics
    from video_knowledge_mcp.knowledge.topics import TopicResolution

    async def plain(names, *, create=True):
        return TopicResolution(values=list(names))

    with monkeypatch.context() as patch:
        patch.setattr(app.topics, "resolve", plain)
        first = await app.articles.save(_draft(topics=["AI"]))
    assert _props(vault, first.article_path)["topics"] == ["AI"]
    await link_topics(app, dry_run=False)
    assert _props(vault, first.article_path)["topics"] == ["[[AI]]"]
    again = await app.articles.save(_draft(topics=["AI"], update_existing=True))
    assert again.status == "updated"  # not a "(rev N)": the migration edit was tracked


async def test_topic_whose_file_name_collides_with_a_note_is_left_as_text(
    app: AppContainer, vault: Path
) -> None:
    other = vault / "Knowledge" / "Other" / "Foo Bar.md"
    other.parent.mkdir(parents=True)
    other.write_text("---\ntype: concept\n---\n# Foo Bar\n", encoding="utf-8")
    outcome = await app.articles.save(_draft(topics=["Foo: Bar"]))
    assert _props(vault, outcome.article_path)["topics"] == ["Foo: Bar"]
    assert outcome.created_topics == []
    assert any("Foo: Bar" in w and "not a topic hub" in w for w in outcome.warnings)
    assert not (vault / "Topics" / "Foo Bar.md").exists()


async def test_topics_folder_is_configurable(settings: Settings, vault: Path) -> None:
    custom = settings.model_copy(
        update={"vault": settings.vault.model_copy(update={"topics_dir": "Mapas/Temas"})}
    )
    _seed(custom)
    container = AppContainer(custom)
    await container.startup()
    try:
        outcome = await container.articles.save(_draft(topics=["AI"]))
    finally:
        await container.shutdown()
    assert outcome.created_topics == ["Mapas/Temas/AI.md"]
