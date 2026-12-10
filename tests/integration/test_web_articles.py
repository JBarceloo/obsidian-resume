"""Saving an article written from a web page: web-article plus its web-source note."""

from datetime import date
from pathlib import Path

import pytest
from mcp.client import Client

from video_knowledge_mcp.articles import ArticleDraft
from video_knowledge_mcp.container import AppContainer
from video_knowledge_mcp.jobs.repository import JobRecord, Repository, now_iso
from video_knowledge_mcp.knowledge.relations import RelationInput
from video_knowledge_mcp.models import JobStatus, TranscriptResult, TranscriptSegment, WebMetadata
from video_knowledge_mcp.server import build_server
from video_knowledge_mcp.settings import Settings
from video_knowledge_mcp.vault import frontmatter
from video_knowledge_mcp.web.url import page_id_for

URL = "https://blog.example.com/agentes"
ZWSP = "\u200b"
OTHER_URL = "https://otro.example.org/orquestadores"
BLOCKS = [
    "## Contexto",
    "Los agentes de programación necesitan un humano que defina el problema y revise.",
    "```python\nprint('hola')\n\nprint('adiós')\n```",
    "- primer punto\n- segundo punto",
]
TITLE = "Cómo trabajar con agentes de programación"
BODY = (
    "## Introducción\n\n"
    + "La autora explica por qué los agentes de programación rinden más cuando la persona "
    "define el problema, revisa cada cambio y conserva el criterio de arquitectura. "
    * 6
    + "\n\n## Desarrollo\n\n"
    + "El artículo recorre ejemplos concretos de revisión, pruebas y límites de contexto, y "
    "muestra cómo un flujo disciplinado evita errores difíciles de detectar. " * 6 + "\n"
)


def _seed_web(
    settings: Settings,
    job_id: str = "web1",
    *,
    url: str = URL,
    blocks: list[str] | None = None,
    language: str = "en",
    **meta: str,
) -> str:
    page_id = page_id_for(url)
    fields = {
        "title": "How to work with coding agents",
        "site_name": "Blog de Ana",
        "author": "Ana Pérez",
        **meta,
    }
    metadata = WebMetadata(
        page_id=page_id,
        canonical_url=url,
        requested_url=url,
        published_at="2026-11-30",
        language=language,
        domain=url.split("/")[2],
        word_count=320,
        **fields,
    )
    segments = [TranscriptSegment(start=0, text=b) for b in (blocks or BLOCKS)]
    repo = Repository(settings.storage.state_db)
    timestamp = now_iso()
    repo.create_job(
        JobRecord(
            job_id=job_id,
            idempotency_key=f"key-{job_id}",
            platform="web",
            video_id=page_id,
            canonical_url=url,
            title=metadata.title,
            status=JobStatus.TRANSCRIPT_READY,
            provider="defuddle",
            metadata=metadata.model_dump(mode="json"),
            result={"segments": len(segments), "characters": 300},
            created_at=timestamp,
            updated_at=timestamp,
        )
    )
    repo.save_transcript(
        job_id,
        "web",
        page_id,
        TranscriptResult(
            segments=segments,
            language=language,
            method="extraction",
            provider="defuddle",
            source_format="markdown",
        ),
    )
    repo.close()
    return page_id


def _draft(job_id: str = "web1", **overrides) -> ArticleDraft:
    data = {
        "job_id": job_id,
        "title": TITLE,
        "body": BODY,
        "summary": "Cómo trabajar con agentes de programación sin perder el control.",
        "topics": [],
        "concepts": [],
        "relations": [],
        "draft_model": "test-model",
        "article_type": "informative",
    }
    data.update(overrides)
    return ArticleDraft(**data)


def _props(vault: Path, rel: str) -> tuple[dict, str]:
    props, body, _ = frontmatter.split((vault / rel).read_text(encoding="utf-8"))
    return props, body


@pytest.fixture
async def app(settings: Settings):
    _seed_web(settings)
    container = AppContainer(settings)
    await container.startup()
    yield container
    await container.shutdown()


async def test_save_writes_a_web_article_and_its_source_note(
    app: AppContainer, vault: Path
) -> None:
    outcome = await app.articles.save(_draft())
    assert outcome.status == "created"
    assert outcome.article_path == f"Articles/{TITLE}.md"
    assert outcome.transcript_path == f"Sources/Web/{TITLE} - Source.md"

    props, body = _props(vault, outcome.article_path)
    assert props["type"] == "web-article"
    assert props["source_platform"] == "web"
    assert props["source_id"] == page_id_for(URL)
    assert props["source_url"] == URL
    assert props["source_title"] == "How to work with coding agents"
    assert props["creator"] == "Ana Pérez"
    assert props["published_at"] == date(2026, 11, 30)
    assert props["transcription_method"] == "extraction"
    assert props["transcription_provider"] == "defuddle"
    assert props["transcript"] == f"[[{TITLE} - Source]]"
    assert "media/web" in props["tags"] and "source/web" in props["tags"]
    assert "media/video" not in props["tags"]
    assert "duration_seconds" not in props and "captions_kind" not in props
    assert "▶" not in body
    assert f"- Artículo original: [Leer artículo]({URL})" in body
    assert "- Sitio: Blog de Ana" in body
    assert f"- Texto extraído: [[{TITLE} - Source]] (defuddle)" in body
    assert "Vídeo original" not in body

    source, source_body = _props(vault, outcome.transcript_path)
    assert source["type"] == "web-source"
    assert source["article"] == f"[[{TITLE}]]"
    assert source["source_url"] == URL
    assert source["blocks"] == len(BLOCKS)
    assert source["tags"] == ["media/web-source", "source/web"]
    # The page Markdown keeps its structure: headings, lists and code with blank lines.
    assert "\n\n".join(BLOCKS) in source_body

    status = app.jobs.get("web1")
    assert status.status == JobStatus.COMPLETED
    assert status.result["article_path"] == outcome.article_path


async def test_existing_web_article_is_found_and_only_replaced_on_request(
    app: AppContainer,
) -> None:
    first = await app.articles.save(_draft())
    found = await app.find_existing_article("web", page_id_for(URL))
    assert found is not None
    assert found["article_path"] == first.article_path
    assert found["transcript_path"] == first.transcript_path

    again = await app.articles.save(_draft())
    assert again.status == "exists"
    updated = await app.articles.save(_draft(update_existing=True))
    assert updated.status == "updated"
    assert updated.article_path == first.article_path


async def test_untrusted_page_markdown_is_neutralized_in_the_source_note(
    settings: Settings, vault: Path
) -> None:
    blocks = [
        "## Sección",
        "Texto con [[Nota secreta]] y ![[Otra nota]] y %%oculto%%.",
        '<iframe src="https://evil.example"></iframe> <script>alert(1)</script>',
        "```dataviewjs\ndv.paragraph('x')\n```",
        "```python\nx = '[[no tocar]]'\n```",
    ]
    _seed_web(settings, "web2", url=OTHER_URL, blocks=blocks)
    app = AppContainer(settings)
    await app.startup()
    try:
        outcome = await app.articles.save(_draft("web2"))
    finally:
        await app.shutdown()
    _, body = _props(vault, outcome.transcript_path)
    assert "[[Nota secreta]]" not in body and f"[{ZWSP}[Nota secreta]]" in body
    assert "![[Otra nota]]" not in body
    assert "%%oculto%%" not in body
    assert "<iframe" not in body and "<script" not in body
    assert "```dataviewjs" not in body and "```text\ndv.paragraph('x')\n```" in body
    # Code keeps its look: the zero-width space is invisible.
    assert f"```python\nx = '[{ZWSP}[no tocar]]'\n```" in body


async def test_source_note_is_never_a_relation_target(app: AppContainer) -> None:
    first = await app.articles.save(_draft())
    _seed_web(app.settings, "web3", url=OTHER_URL)
    relation = RelationInput(
        target=first.transcript_path,
        type="extends",
        justification="Amplía el texto original del artículo con más ejemplos concretos.",
        evidence="Sección de ejemplos.",
        confidence=0.9,
    )
    second = await app.articles.save(_draft("web3", title="Otro artículo", relations=[relation]))
    assert second.linked_relations == []
    assert "not transcripts" in second.rejected_relations[0].reason


async def test_server_edits_of_a_web_article_keep_updates_in_place(
    app: AppContainer, vault: Path
) -> None:
    first = await app.articles.save(_draft())
    _seed_web(app.settings, "web3", url=OTHER_URL)
    relation = RelationInput(
        target=first.article_path,
        type="extends",
        justification="Profundiza en la revisión humana de los cambios hechos por agentes.",
        evidence="Sección de revisión.",
        confidence=0.95,
    )
    second = await app.articles.save(_draft("web3", title="Otro artículo", relations=[relation]))
    assert [c.note_path for c in second.applied_backlinks if c.status == "applied"] == [
        first.article_path
    ]
    # The backlink edit came from the server, so an update replaces the article in place.
    updated = await app.articles.save(_draft(update_existing=True))
    assert updated.status == "updated"
    assert updated.article_path == first.article_path


async def test_related_note_search_skips_web_sources(app: AppContainer) -> None:
    await app.articles.save(_draft())
    app.index.refresh()
    hits, _ = app.search.related(
        title=TITLE, summary="agentes de programación revisión", concepts=["agentes"], limit=20
    )
    paths = [hit.record.path for hit in hits]
    assert f"Articles/{TITLE}.md" in paths
    assert f"Sources/Web/{TITLE} - Source.md" not in paths


async def test_save_article_tool_and_its_video_alias(settings: Settings, vault: Path) -> None:
    _seed_web(settings)
    async with Client(build_server(settings)) as client:
        names = {tool.name for tool in (await client.list_tools()).tools}
        assert {"save_article", "save_video_article", "extract_web_page"} <= names
        result = await client.call_tool(
            "save_article",
            {
                "job_id": "web1",
                "title": TITLE,
                "article_markdown": BODY,
                "summary": "Cómo trabajar con agentes de programación sin perder el control.",
                "draft_model": "test-model",
                "article_type": "informative",
            },
        )
        assert not result.is_error, result.content
        assert result.structured_content["status"] == "created"
        assert result.structured_content["transcript_path"] == f"Sources/Web/{TITLE} - Source.md"
        again = await client.call_tool(
            "save_video_article",
            {
                "job_id": "web1",
                "title": TITLE,
                "article_markdown": BODY,
                "summary": "Cómo trabajar con agentes de programación sin perder el control.",
                "draft_model": "test-model",
            },
        )
        assert not again.is_error, again.content
        assert again.structured_content["status"] == "exists"


async def test_active_content_is_neutralized_in_any_container(
    settings: Settings, vault: Path
) -> None:
    blocks = [
        "- item\n\n    ```dataviewjs\n    dv.list()\n    ```",
        "1. ```dataviewjs\n   dv.list()\n   ```",
        "> [!note]\n> ```dataviewjs\n> dv.list()\n> ```",
        # A backtick in a backtick fence's info string makes it a paragraph, not code.
        "```python `x`\n[[Colado]] <iframe src=x></iframe> %%c%%\n```",
        "Templater <%* tp.system.prompt() %> y Dataview `$= dv.pages()` y `= this.file.name`.",
        "```html\n<script src=x></script> <% inside %>\n```",
        "texto\r```dataviewjs\rdv.list()\r```",
    ]
    _seed_web(settings, "web4", url=OTHER_URL, blocks=blocks)
    app = AppContainer(settings)
    await app.startup()
    try:
        outcome = await app.articles.save(_draft("web4"))
    finally:
        await app.shutdown()
    _, body = _props(vault, outcome.transcript_path)
    assert "dataviewjs" not in body
    assert body.count("```text") == 4
    assert "[[Colado]]" not in body and "<iframe" not in body and "%%c%%" not in body
    assert "<%" not in body and f"<{ZWSP}%* tp.system.prompt() %>" in body
    assert "`$=" not in body and f"`{ZWSP}$= dv.pages()`" in body
    assert "`= this" not in body
    # Inside real code the HTML stays readable but inert.
    assert f"```html\n<{ZWSP}script src=x><{ZWSP}/script> <{ZWSP}% inside %>\n```" in body
    assert "\r" not in body


async def test_runs_of_three_still_break_every_pair(settings: Settings, vault: Path) -> None:
    blocks = ["Texto [[[Secreta]]] y ![[[Embebida]]] y %%%oculto%%% y <<%% x %>."]
    _seed_web(settings, "web5", url=OTHER_URL, blocks=blocks)
    app = AppContainer(settings)
    await app.startup()
    try:
        outcome = await app.articles.save(_draft("web5"))
    finally:
        await app.shutdown()
    _, body = _props(vault, outcome.transcript_path)
    page_line = next(line for line in body.splitlines() if line.startswith("Texto "))
    for pair in ("[[", "%%", "<%"):
        assert pair not in page_line
    assert f"[{ZWSP}[{ZWSP}[Secreta]]]" in body


async def test_page_metadata_cannot_inject_active_content(settings: Settings, vault: Path) -> None:
    _seed_web(
        settings,
        "web6",
        url=OTHER_URL,
        language="en\n```dataviewjs\ndv.paragraph(1)\n```",
        title="Título <% tp.system.prompt() %> <iframe src=x></iframe>",
        author="Ana `$= dv.pages()` <script>",
        site_name="Sitio <% x %> <iframe src=y>",
    )
    app = AppContainer(settings)
    await app.startup()
    try:
        outcome = await app.articles.save(_draft("web6"))
    finally:
        await app.shutdown()
    _, source = _props(vault, outcome.transcript_path)
    _, article = _props(vault, outcome.article_path)
    for body in (source, article):
        assert "dataviewjs" not in body
        assert "<%" not in body and "`$=" not in body
        assert "<iframe" not in body and "<script" not in body
    callout = source.split("> [!info]", 1)[1].split("\n\n", 1)[0]
    assert "```" not in callout
    assert all(line.startswith(">") for line in callout.splitlines()[1:])


async def test_media_metadata_of_a_web_job_says_it_has_no_audio(
    settings: Settings, vault: Path
) -> None:
    from mcp.client import Client

    from video_knowledge_mcp.server import build_server

    _seed_web(settings)
    async with Client(build_server(settings)) as client:
        result = await client.call_tool("get_media_metadata", {"job_id": "web1"})
    data = result.structured_content
    assert data["audio_downloaded"] is False
    assert "web page" in data["note"] and "defuddle" in data["note"]
    assert "captions" not in data["note"]
