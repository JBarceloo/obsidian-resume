"""save_video_article: files, links, idempotency, revisions, relations and rollback."""

import json
import os
from datetime import date
from pathlib import Path

import pytest
from mcp.client import Client

from video_knowledge_mcp.articles import ArticleDraft
from video_knowledge_mcp.container import AppContainer
from video_knowledge_mcp.errors import ErrorCode, VideoKnowledgeError
from video_knowledge_mcp.jobs.repository import JobRecord, Repository, now_iso
from video_knowledge_mcp.knowledge.relations import RelationInput
from video_knowledge_mcp.models import (
    JobStatus,
    TranscriptResult,
    TranscriptSegment,
    VideoMetadata,
)
from video_knowledge_mcp.server import build_server
from video_knowledge_mcp.settings import Settings
from video_knowledge_mcp.vault import frontmatter

BODY = """\
## Introducción

El autor presenta cómo los agentes conservan memoria entre sesiones y por qué importa \
para tareas largas (01:10).

## Desarrollo

Explica que la memoria episódica guarda hechos concretos, mientras que la memoria \
semántica resume conocimiento estable. Compara ambos enfoques con ejemplos de [[Agent Memory]].

## Conclusiones

Concluye que la memoria persistente es útil si se filtra lo que se guarda.
"""

SEGMENTS = [
    TranscriptSegment(start=0, end=4, text="Welcome to the channel.", speaker="Speaker 1"),
    TranscriptSegment(start=4, end=9, text="Today: agent memory [[Injected]] %%x%%."),
    TranscriptSegment(start=70, end=75, text="Memory must be filtered."),
]


def _metadata(video_id: str = "dQw4w9WgXcQ") -> VideoMetadata:
    return VideoMetadata(
        platform="youtube",
        video_id=video_id,
        canonical_url=f"https://www.youtube.com/watch?v={video_id}",
        title="Agent memory explained",
        creator="Some Channel",
        creator_url="https://www.youtube.com/@some",
        duration_seconds=600,
        published_at="2026-11-30",
        language="en",
    )


def _seed(
    settings: Settings,
    job_id: str = "job1",
    *,
    video_id: str = "dQw4w9WgXcQ",
    transcript: bool = True,
    segments: list[TranscriptSegment] | None = None,
) -> None:
    repo = Repository(settings.storage.state_db)
    metadata = _metadata(video_id)
    timestamp = now_iso()
    repo.create_job(
        JobRecord(
            job_id=job_id,
            idempotency_key=f"key-{job_id}",
            platform="youtube",
            video_id=video_id,
            canonical_url=metadata.canonical_url,
            title=metadata.title,
            status=JobStatus.TRANSCRIPT_READY if transcript else JobStatus.FAILED,
            metadata=metadata.model_dump(mode="json"),
            created_at=timestamp,
            updated_at=timestamp,
        )
    )
    if transcript:
        repo.save_transcript(
            job_id,
            "youtube",
            video_id,
            TranscriptResult(
                segments=segments or SEGMENTS,
                language="en",
                method="captions",
                provider="youtube",
                captions_kind="manual",
                source_format="vtt",
            ),
        )
    repo.close()


def _draft(job_id: str = "job1", **overrides) -> ArticleDraft:
    data = {
        "job_id": job_id,
        "title": "Memoria de agentes: episódica y semántica",
        "body": BODY,
        "summary": "Cómo los agentes conservan memoria y por qué hay que filtrarla.",
        "topics": ["IA"],
        "concepts": ["Agent Memory"],
        "relations": [],
        "draft_model": "test-model",
        "tags": ["ia agents", "#memoria"],
    }
    data.update(overrides)
    return ArticleDraft(**data)


def _concept(vault: Path) -> None:
    folder = vault / "Knowledge" / "AI"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "Agent Memory.md").write_text(
        "---\ntype: concept\ntitle: Agent Memory\naliases: [Memoria de agentes]\n---\n"
        "# Agent Memory\n\nDefinición.\n",
        encoding="utf-8",
    )


def _relation(**overrides) -> RelationInput:
    data = {
        "target": "Knowledge/AI/Agent Memory.md",
        "type": "extends",
        "justification": "El vídeo amplía la nota con la distinción entre memoria episódica "
        "y memoria semántica.",
        "evidence": "01:10 — explica ambos tipos con ejemplos.",
        "confidence": 0.9,
    }
    data.update(overrides)
    return RelationInput(**data)


@pytest.fixture
async def app(settings: Settings, vault: Path):
    _concept(vault)
    _seed(settings)
    container = AppContainer(settings)
    await container.startup()
    yield container
    await container.shutdown()


async def test_save_creates_linked_article_and_verbatim_transcript(
    app: AppContainer, vault: Path
) -> None:
    outcome = await app.articles.save(_draft(relations=[_relation()]))
    assert outcome.status == "created"
    stem = "Memoria de agentes episódica y semántica"
    assert outcome.article_path == f"Articles/{stem}.md"
    assert outcome.transcript_path == f"Sources/Transcripts/{stem} - Transcript.md"

    article = (vault / outcome.article_path).read_text(encoding="utf-8")
    props, body, _ = frontmatter.split(article)
    assert props["type"] == "video-article"
    assert props["source_id"] == "dQw4w9WgXcQ"
    assert props["transcription_method"] == "captions"
    assert props["captions_kind"] == "manual"
    assert props["transcript"] == f"[[{stem} - Transcript]]"
    assert props["extends"] == ["[[Agent Memory]]"]
    assert props["related_notes"] == ["[[Agent Memory]]"]
    assert props["tags"] == ["media/video", "source/youtube", "ia-agents", "memoria"]
    assert props["review_status"] == "none"
    assert "published_at: 2026-11-30\n" in article  # unquoted: a Date property in Obsidian
    assert body.startswith(f"\n# {_draft().title}\n\n## Introducción")
    assert "## Relaciones con mi conocimiento\n\n- [[Agent Memory]] — `extends`:" in body
    assert "Evidencia: 01:10" in body
    assert "- Vídeo original: [Ver vídeo](https://www.youtube.com/watch?v=dQw4w9WgXcQ)" in body

    transcript = (vault / outcome.transcript_path).read_text(encoding="utf-8")
    tprops, tbody, _ = frontmatter.split(transcript)
    assert tprops["type"] == "video-transcript"
    assert tprops["article"] == f"[[{stem}]]"
    assert tprops["language"] == "en"
    assert len(tprops["text_sha256"]) == 64
    assert "[00:00](https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=0s) **Speaker 1:** " in tbody
    assert "Welcome to the channel." in tbody
    assert "Memory must be filtered." in tbody
    # Untrusted transcript text cannot create links or hidden comments.
    assert "[[Injected]]" not in tbody
    assert "\\[\\[Injected\\]\\]" in tbody
    assert "\\%\\%x\\%\\%" in tbody

    record = app.jobs.get("job1")
    assert record.status == JobStatus.COMPLETED
    assert record.result["article_path"] == outcome.article_path
    assert record.result["transcript_path"] == outcome.transcript_path
    assert app.index.get(outcome.article_path) is not None


async def test_second_save_is_a_no_op(app: AppContainer, vault: Path) -> None:
    first = await app.articles.save(_draft())
    before = sorted(p.relative_to(vault) for p in vault.rglob("*.md"))
    mtime = (vault / first.article_path).stat().st_mtime_ns
    again = await app.articles.save(_draft(body=BODY + "\nCambio.\n"))
    assert again.status == "exists"
    assert again.article_path == first.article_path
    assert again.transcript_path == first.transcript_path
    assert sorted(p.relative_to(vault) for p in vault.rglob("*.md")) == before
    assert (vault / first.article_path).stat().st_mtime_ns == mtime
    assert await app.find_existing_article("youtube", "dQw4w9WgXcQ") == {
        "article_path": first.article_path,
        "transcript_path": first.transcript_path,
        "processed_at": date.today().isoformat(),
    }


async def test_update_replaces_untouched_article(app: AppContainer, vault: Path) -> None:
    first = await app.articles.save(_draft())
    updated = await app.articles.save(
        _draft(body=BODY + "\n## Implicaciones\n\nNueva sección.\n", update_existing=True)
    )
    assert updated.status == "updated"
    assert updated.article_path == first.article_path
    assert "Nueva sección." in (vault / first.article_path).read_text(encoding="utf-8")
    # Same transcript text: the transcript note is reused, not duplicated.
    assert updated.transcript_path == first.transcript_path
    assert len(list((vault / "Sources" / "Transcripts").glob("*.md"))) == 1


async def test_update_never_overwrites_manual_edits(app: AppContainer, vault: Path) -> None:
    first = await app.articles.save(_draft())
    article = vault / first.article_path
    edited = article.read_text(encoding="utf-8") + "\nMis notas personales.\n"
    article.write_text(edited, encoding="utf-8")
    outcome = await app.articles.save(_draft(update_existing=True))
    assert outcome.status == "revision_created"
    assert outcome.article_path.endswith(" (rev 2).md")
    assert article.read_text(encoding="utf-8") == edited
    assert outcome.warnings and "edited by hand" in outcome.warnings[0]
    # A later update targets the revision this server wrote, still never the edited original.
    again = await app.articles.save(_draft(update_existing=True))
    assert again.status == "updated"
    assert again.article_path == outcome.article_path
    assert article.read_text(encoding="utf-8") == edited


async def test_relation_validation(app: AppContainer, vault: Path) -> None:
    (vault / "Index.md").write_text("# a\n")
    (vault / "Otro").mkdir()
    (vault / "Otro" / "Index.md").write_text("# b\n")
    relations = [
        _relation(),
        _relation(type="supports", confidence=0.5),
        _relation(target="Nota inexistente"),
        _relation(target="Index"),
        _relation(type="contradicts"),
        _relation(type="related_to", justification="comparten la palabra memoria"),
    ]
    outcome = await app.articles.save(_draft(relations=relations))
    assert [(r.target_path, r.type) for r in outcome.linked_relations] == [
        ("Knowledge/AI/Agent Memory.md", "extends")
    ]
    assert [(r.target_path, r.type) for r in outcome.pending_relations] == [
        ("Knowledge/AI/Agent Memory.md", "supports")
    ]
    reasons = {(r.target, r.type): r.reason for r in outcome.rejected_relations}
    assert "not found" in reasons[("Nota inexistente", "extends")]
    assert "ambiguous" in reasons[("Index", "extends")]
    assert "target_claim" in reasons[("Knowledge/AI/Agent Memory.md", "contradicts")]
    assert "too thin" in reasons[("Knowledge/AI/Agent Memory.md", "related_to")]

    props, body, _ = frontmatter.split((vault / outcome.article_path).read_text(encoding="utf-8"))
    assert "supports" not in props  # pending relations are not graph links
    assert props["review_status"] == "pending"
    assert "`supports`" not in body
    # The weak relation is a proposal (article line + backlink), nothing written for it.
    assert outcome.proposal is not None
    assert [(c.kind, c.relation_type) for c in outcome.proposal.changes] == [
        ("relation", "supports"),
        ("backlink", "supports"),
    ]
    assert all("link threshold" in c.reason for c in outcome.proposal.changes)
    # The confident `extends` relation got its backlink in the managed section.
    assert [(c.note_path, c.status) for c in outcome.applied_backlinks] == [
        ("Knowledge/AI/Agent Memory.md", "applied")
    ]
    concept = (vault / "Knowledge/AI/Agent Memory.md").read_text(encoding="utf-8")
    assert concept.endswith(
        "## Vídeos y documentos relacionados\n\n- [[Memoria de agentes episódica "
        "y semántica]] — `extends`: El vídeo amplía la nota con la distinción entre memoria "
        "episódica y memoria semántica.\n"
    )


async def test_contradiction_with_claims_is_accepted(app: AppContainer, vault: Path) -> None:
    relation = _relation(
        type="contradicts",
        target_claim="La memoria debe guardarlo todo.",
        source_claim="La memoria debe filtrarse.",
        contradiction_kind="opinion",
    )
    outcome = await app.articles.save(_draft(relations=[relation]))
    props, body, _ = frontmatter.split((vault / outcome.article_path).read_text(encoding="utf-8"))
    assert props["contradicts"] == ["[[Agent Memory]]"]
    assert props["has_contradictions"] is True
    assert "Afirmación de la nota: «La memoria debe guardarlo todo.»" in body


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("---\ntitle: x\n---\n" + BODY, "frontmatter"),
        ("## Uno\n\nCorto.\n\n## Dos\n\nCorto.\n", "characters"),
        ("Texto sin secciones. " * 30, "two '## ' sections"),
    ],
)
async def test_invalid_bodies_write_nothing(
    app: AppContainer, vault: Path, body: str, message: str
) -> None:
    with pytest.raises(VideoKnowledgeError) as exc_info:
        await app.articles.save(_draft(body=body))
    assert exc_info.value.code == ErrorCode.VALIDATION_ERROR
    assert message in exc_info.value.message
    assert not (vault / "Articles").exists() and not (vault / "Sources").exists()


async def test_managed_sections_from_agent_are_dropped(app: AppContainer, vault: Path) -> None:
    body = f"# Título repetido\n\n{BODY}\n## Fuente\n\n- inventada\n"
    outcome = await app.articles.save(_draft(body=body))
    text = (vault / outcome.article_path).read_text(encoding="utf-8")
    assert "Título repetido" not in text
    assert "inventada" not in text
    assert text.count("## Fuente") == 1


async def test_failed_job_writes_nothing(settings: Settings, vault: Path) -> None:
    _seed(settings, "failed", video_id="aaaaaaaaaaa", transcript=False)
    app = AppContainer(settings)
    await app.startup()
    try:
        with pytest.raises(VideoKnowledgeError) as exc_info:
            await app.articles.save(_draft("failed"))
        assert exc_info.value.code == ErrorCode.JOB_NOT_READY
        assert not (vault / "Articles").exists() and not (vault / "Sources").exists()
    finally:
        await app.shutdown()


async def test_article_failure_rolls_back_transcript(
    app: AppContainer, vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = app.vault.create_note

    async def failing(rel: str, content: str, **kwargs):
        if rel.startswith("Articles/"):
            raise OSError("disk full")
        return await original(rel, content, **kwargs)

    monkeypatch.setattr(app.vault, "create_note", failing)
    with pytest.raises(OSError, match="disk full"):
        await app.articles.save(_draft())
    assert not list((vault / "Sources" / "Transcripts").glob("*.md"))
    assert app.jobs.get("job1").status == JobStatus.TRANSCRIPT_READY


async def test_name_collision_uses_video_id(app: AppContainer, vault: Path) -> None:
    articles = vault / "Articles"
    articles.mkdir(parents=True)
    stem = "Memoria de agentes episódica y semántica"
    (articles / f"{stem}.md").write_text("# Nota ajena del usuario\n", encoding="utf-8")
    outcome = await app.articles.save(_draft())
    assert outcome.article_path == f"Articles/{stem} - dQw4w9WgXcQ.md"
    assert (articles / f"{stem}.md").read_text(encoding="utf-8") == "# Nota ajena del usuario\n"


async def test_no_vault_configured(tmp_path: Path) -> None:
    settings = Settings.model_validate(
        {"storage": {"state_db": str(tmp_path / "s" / "state.db"), "temp_dir": str(tmp_path / "c")}}
    )
    app = AppContainer(settings)
    assert await app.find_existing_article("youtube", "x") is None
    with pytest.raises(VideoKnowledgeError) as exc_info:
        _ = app.articles
    assert exc_info.value.code == ErrorCode.VAULT_NOT_CONFIGURED
    app.repository.close()


async def test_mcp_save_video_article(settings: Settings, vault: Path) -> None:
    _concept(vault)
    _seed(settings)
    async with Client(build_server(settings)) as client:
        names = {tool.name for tool in (await client.list_tools()).tools}
        assert {"get_article_guidelines", "save_video_article"} <= names
        guidelines = await client.call_tool("get_article_guidelines", {})
        text = guidelines.structured_content["guidelines"]
        assert "contradicts" in text
        for article_type in ("informative", "tutorial", "interview", "talk", "review", "news"):
            assert f"`{article_type}`" in text
        result = await client.call_tool(
            "save_video_article",
            {
                "job_id": "job1",
                "title": "Memoria de agentes",
                "article_markdown": BODY,
                "summary": "Cómo los agentes conservan memoria.",
                "draft_model": "test-model",
                "concepts": ["Agent Memory"],
                "relations": [_relation().model_dump(exclude_none=True)],
                "article_type": "informative",
            },
        )
        assert not result.is_error, result.content
        data = result.structured_content
        assert data["status"] == "created"
        assert data["article_path"].startswith("Articles/")
        assert data["linked_relations"][0]["type"] == "extends"
        props, _, _ = frontmatter.split((vault / data["article_path"]).read_text(encoding="utf-8"))
        assert props["article_type"] == "informative"

        status = await client.call_tool("get_job_status", {"job_id": "job1"})
        assert status.structured_content["status"] == "completed"
        assert status.structured_content["article"]["article_path"] == data["article_path"]

        bad = await client.call_tool(
            "save_video_article",
            {
                "job_id": "missing",
                "title": "x" * 5,
                "article_markdown": BODY,
                "summary": "Resumen suficientemente largo.",
                "draft_model": "m",
            },
        )
        assert bad.is_error
        payload = json.loads(bad.content[0].text[bad.content[0].text.index("{") :])
        assert payload["error"]["code"] == "job_not_found"
    assert not any(name.startswith(".vk-") for _, _, files in os.walk(vault) for name in files)


def test_untrusted_metadata_and_line_separators_are_neutralized() -> None:
    from video_knowledge_mcp.articles import _neutralize, _source_section

    assert _neutralize("a\r```dataviewjs dv.evil()\x85```") == "a ```dataviewjs dv.evil() ```"
    metadata = _metadata().model_copy(
        update={"creator": "C](javascript:alert(1)) [[Evil]]", "creator_url": "https://e/)\n[[x]]"}
    )
    transcript = TranscriptResult(
        segments=SEGMENTS, language="en", method="captions", provider="youtube"
    )
    section = _source_section(metadata, transcript, "[[T]]")
    assert "[[Evil]]" not in section and "[[x]]" not in section
    assert "javascript:" not in section.split("(", 1)[0]
    assert section.count("\n") == 5


CHAPTER_BODY = (
    BODY.replace("## Desarrollo", "## Desarrollo · [01:10]").replace(
        "## Conclusiones", "## Conclusiones [1:02:03]"
    )
    + "\n```\n## Not a heading [00:05]\n```\n"
)


async def test_article_type_is_recorded_in_frontmatter(app: AppContainer, vault: Path) -> None:
    outcome = await app.articles.save(_draft(article_type="informative"))
    props, _, _ = frontmatter.split((vault / outcome.article_path).read_text(encoding="utf-8"))
    assert props["article_type"] == "informative"


async def test_article_type_is_omitted_when_not_given(app: AppContainer, vault: Path) -> None:
    outcome = await app.articles.save(_draft())
    props, _, _ = frontmatter.split((vault / outcome.article_path).read_text(encoding="utf-8"))
    assert "article_type" not in props


async def test_chapter_timestamps_become_links_below_clean_headings(
    app: AppContainer, vault: Path
) -> None:
    outcome = await app.articles.save(_draft(body=CHAPTER_BODY))
    _, body, _ = frontmatter.split((vault / outcome.article_path).read_text(encoding="utf-8"))
    url = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    assert f"## Desarrollo\n\n[▶ 01:10]({url}&t=70s)\n\nExplica" in body
    assert f"## Conclusiones\n\n[▶ 1:02:03]({url}&t=3723s)\n\nConcluye" in body
    # Inline timestamps in prose and headings inside code fences are left alone.
    assert "por qué importa para tareas largas (01:10)." in body
    assert "## Not a heading [00:05]" in body


async def test_default_layout_names_notes_by_title_without_date(
    app: AppContainer, vault: Path
) -> None:
    outcome = await app.articles.save(_draft(title="Memoria: episódica y semántica"))
    assert outcome.article_path == "Articles/Memoria episódica y semántica.md"
    assert (
        outcome.transcript_path
        == "Sources/Transcripts/Memoria episódica y semántica - Transcript.md"
    )
    props, _, _ = frontmatter.split((vault / outcome.article_path).read_text(encoding="utf-8"))
    assert props["title"] == "Memoria: episódica y semántica"
    assert str(props["published_at"]) == "2026-11-30"  # the date stays as a property
