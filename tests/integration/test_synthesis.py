"""Read side of the vault: notes per topic and synthesis notes."""

import json
from pathlib import Path

from mcp.client import Client

from video_knowledge_mcp.server import build_server
from video_knowledge_mcp.settings import Settings
from video_knowledge_mcp.vault import frontmatter

CONTENT = (
    "## Puntos de acuerdo\n\n"
    + "Ambos artículos coinciden en que la persona debe definir el problema y revisar cada "
    "cambio que propone el agente, porque el criterio de arquitectura no se delega. "
    * 3
    + "\n\n## Desacuerdos\n\nUno prioriza la velocidad y el otro la revisión exhaustiva.\n"
)


def _note(vault: Path, rel: str, note_type: str, title: str, extra: str = "") -> None:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"---\ntype: {note_type}\ntitle: {title}\n{extra}---\n# {title}\n\nTexto de {title}.\n",
        encoding="utf-8",
    )


def _seed_vault(vault: Path) -> None:
    _note(vault, "Topics/Agentes de IA.md", "topic", "Agentes de IA", "aliases: [AI agents]\n")
    _note(
        vault,
        "Articles/Agentes A.md",
        "video-article",
        "Agentes A",
        'topics: ["[[Agentes de IA]]"]\nsummary: Resumen A.\npublished_at: 2026-11-01\n',
    )
    _note(
        vault,
        "Articles/Agentes B.md",
        "web-article",
        "Agentes B",
        'topics: ["[[Agentes de IA]]"]\nsummary: Resumen B.\npublished_at: 2026-11-20\n',
    )
    _note(
        vault,
        "Knowledge/Agentes de IA/Harness.md",
        "concept",
        "Harness",
        'topics: ["[[Agentes de IA]]"]\n',
    )
    _note(vault, "Articles/Otro.md", "video-article", "Otro", "topics: [Cocina]\n")
    # Mentions the hub in its body but not in topics: not part of the topic.
    _note(vault, "Notes/Mención.md", "note", "Mención", "")
    (vault / "Notes/Mención.md").write_text(
        "---\ntype: note\n---\nVer [[Agentes de IA]].\n", encoding="utf-8"
    )
    _note(vault, "Sources/Web/Agentes B - Source.md", "web-source", "Agentes B - Source")


def _error(result) -> dict:
    text = result.content[0].text
    return json.loads(text[text.index("{") :])["error"]


def _props(vault: Path, rel: str) -> tuple[dict, str]:
    props, body, _ = frontmatter.split((vault / rel).read_text(encoding="utf-8"))
    return props, body


async def test_list_topic_notes_returns_the_notes_of_a_topic(
    settings: Settings, vault: Path
) -> None:
    _seed_vault(vault)
    async with Client(build_server(settings)) as client:
        for name in ("Agentes de IA", "AI agents", "[[Agentes de IA]]"):
            result = await client.call_tool("list_topic_notes", {"topic": name})
            assert not result.is_error, result.content
            data = result.structured_content
            assert data["hub"] == "Topics/Agentes de IA.md"
            notes = {n["path"]: n for n in data["notes"]}
            assert set(notes) == {
                "Articles/Agentes A.md",
                "Articles/Agentes B.md",
                "Knowledge/Agentes de IA/Harness.md",
            }
            assert notes["Articles/Agentes B.md"]["type"] == "web-article"
            assert notes["Articles/Agentes B.md"]["summary"] == "Resumen B."
            assert notes["Articles/Agentes B.md"]["date"] == "2026-11-20"
            assert notes["Knowledge/Agentes de IA/Harness.md"]["summary"] == "Texto de Harness."


async def test_unknown_topic_lists_the_existing_ones(settings: Settings, vault: Path) -> None:
    _seed_vault(vault)
    async with Client(build_server(settings)) as client:
        result = await client.call_tool("list_topic_notes", {"topic": "Jardinería"})
        assert result.is_error
        error = _error(result)
        assert error["code"] == "note_not_found"
        assert "Agentes de IA" in error["recovery"]


async def test_save_synthesis_note_writes_a_linked_note(settings: Settings, vault: Path) -> None:
    _seed_vault(vault)
    args = {
        "title": "Cómo trabajar con agentes: lo que dicen mis notas",
        "content": "# Título repetido\n\n" + CONTENT + "\n## Fuentes\n\n- [[Inventada]]\n",
        "source_paths": ["Articles/Agentes A.md", "Agentes B"],
        "topics": ["Agentes de IA", "Productividad"],
        "draft_model": "test-model",
        "question": "¿Qué dicen mis notas sobre trabajar con agentes?",
    }
    async with Client(build_server(settings)) as client:
        result = await client.call_tool("save_synthesis_note", args)
        assert not result.is_error, result.content
        data = result.structured_content
    path = "Syntheses/Cómo trabajar con agentes lo que dicen mis notas.md"
    assert data["path"] == path
    assert data["status"] == "created"
    assert data["created_topics"] == ["Topics/Productividad.md"]
    props, body = _props(vault, path)
    assert props["type"] == "synthesis"
    assert props["title"] == args["title"]
    assert props["question"] == args["question"]
    assert props["topics"] == ["[[Agentes de IA]]", "[[Productividad]]"]
    assert props["sources"] == ["[[Agentes A]]", "[[Agentes B]]"]
    assert props["source_count"] == 2
    assert props["draft_model"] == "test-model"
    assert "knowledge/synthesis" in props["tags"]
    assert body.startswith(f"\n# {args['title']}\n\n## Puntos de acuerdo")
    assert "Título repetido" not in body and "Inventada" not in body
    assert body.endswith("## Fuentes\n\n- [[Agentes A]]\n- [[Agentes B]]\n")

    async with Client(build_server(settings)) as client:
        listed = await client.call_tool("list_topic_notes", {"topic": "Agentes de IA"})
    assert path in {n["path"] for n in listed.structured_content["notes"]}


async def test_synthesis_sources_are_checked(settings: Settings, vault: Path) -> None:
    _seed_vault(vault)
    base = {"title": "Síntesis", "content": CONTENT, "topics": [], "draft_model": "m"}
    cases = [
        (["Articles/Agentes A.md", "Articles/No existe.md"], "does not exist"),
        (["Articles/Agentes A.md", "Sources/Web/Agentes B - Source.md"], "page source"),
    ]
    async with Client(build_server(settings)) as client:
        too_few = await client.call_tool(
            "save_synthesis_note", base | {"source_paths": ["Articles/Agentes A.md"]}
        )
        assert too_few.is_error
        for sources, message in cases:
            result = await client.call_tool("save_synthesis_note", base | {"source_paths": sources})
            assert result.is_error, sources
            error = _error(result)
            assert error["code"] == "validation_error"
            assert message in error["message"]
        short = await client.call_tool(
            "save_synthesis_note",
            base | {"content": "Muy corto." * 5, "source_paths": ["Agentes A", "Agentes B"]},
        )
        assert short.is_error
    assert not (vault / "Syntheses").exists()


async def test_existing_synthesis_is_replaced_only_on_request(
    settings: Settings, vault: Path
) -> None:
    _seed_vault(vault)
    args = {
        "title": "Síntesis de agentes",
        "content": CONTENT,
        "source_paths": ["Agentes A", "Agentes B"],
        "topics": ["Agentes de IA"],
        "draft_model": "m1",
    }
    path = "Syntheses/Síntesis de agentes.md"
    async with Client(build_server(settings)) as client:
        await client.call_tool("save_synthesis_note", args)
        (vault / path).write_text(
            (vault / path)
            .read_text(encoding="utf-8")
            .replace("created_at: ", "created_at: 2026-01-01\nold_created_at: "),
            encoding="utf-8",
        )
        again = await client.call_tool("save_synthesis_note", args)
        assert _error(again)["code"] == "duplicate_detected"
        updated = await client.call_tool(
            "save_synthesis_note",
            args
            | {
                "draft_model": "m2",
                "content": CONTENT + "\nNuevo párrafo.\n",
                "update_existing": True,
            },
        )
        assert not updated.is_error, updated.content
        assert updated.structured_content["status"] == "updated"
    props, body = _props(vault, path)
    assert props["draft_model"] == "m2"
    assert str(props["created_at"]) == "2026-01-01"
    assert "Nuevo párrafo." in body


async def test_a_non_synthesis_note_is_never_replaced(settings: Settings, vault: Path) -> None:
    _seed_vault(vault)
    _note(vault, "Syntheses/Mi nota.md", "note", "Mi nota")
    before = (vault / "Syntheses/Mi nota.md").read_bytes()
    async with Client(build_server(settings)) as client:
        result = await client.call_tool(
            "save_synthesis_note",
            {
                "title": "Mi nota",
                "content": CONTENT,
                "source_paths": ["Agentes A", "Agentes B"],
                "topics": [],
                "draft_model": "m",
                "update_existing": True,
            },
        )
        assert _error(result)["code"] == "duplicate_detected"
    assert (vault / "Syntheses/Mi nota.md").read_bytes() == before


async def test_concept_notes_get_a_summary_from_their_first_paragraph(
    settings: Settings, vault: Path
) -> None:
    _seed_vault(vault)
    (vault / "Knowledge/Agentes de IA/Harness.md").write_text(
        '---\ntype: concept\ntitle: Harness\ntopics: ["[[Agentes de IA]]"]\n---\n'
        "# Harness\n\n## Definición\n\n> [!note] Nota\n\n- lista\n\n"
        "Un harness es el entorno que rodea al modelo:\nherramientas, memoria y bucle. "
        + "Más detalle. " * 40
        + "\n\nSegundo párrafo.\n",
        encoding="utf-8",
    )
    async with Client(build_server(settings)) as client:
        result = await client.call_tool("list_topic_notes", {"topic": "Agentes de IA"})
    notes = {n["path"]: n for n in result.structured_content["notes"]}
    summary = notes["Knowledge/Agentes de IA/Harness.md"]["summary"]
    assert summary.startswith("Un harness es el entorno que rodea al modelo: herramientas")
    assert len(summary) <= 300 and summary.endswith("…")
    assert "Segundo" not in summary
    assert notes["Articles/Agentes A.md"]["summary"] == "Resumen A."


async def test_links_in_the_text_that_are_not_sources_are_reported(
    settings: Settings, vault: Path
) -> None:
    _seed_vault(vault)
    content = CONTENT + "\nVer [[Harness]], [[Agentes A|el primero]] y [[Nota fantasma]].\n"
    async with Client(build_server(settings)) as client:
        result = await client.call_tool(
            "save_synthesis_note",
            {
                "title": "Síntesis con enlaces",
                "content": content,
                "source_paths": ["Agentes A", "Agentes B"],
                "topics": ["Agentes de IA"],
                "draft_model": "m",
            },
        )
        assert not result.is_error, result.content
    warnings = result.structured_content["warnings"]
    assert any("[[Harness]]" in w and "not a source" in w for w in warnings)
    assert any("[[Nota fantasma]]" in w and "does not exist" in w for w in warnings)
    assert not any("Agentes A" in w for w in warnings)
    assert (vault / "Syntheses/Síntesis con enlaces.md").exists()
