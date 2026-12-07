"""Vault safety: paths, file names, frontmatter, managed sections and atomic writes."""

import os
from pathlib import Path

import pytest

from video_knowledge_mcp.errors import ErrorCode, VideoKnowledgeError
from video_knowledge_mcp.knowledge.index import VaultIndex, fold
from video_knowledge_mcp.vault import frontmatter
from video_knowledge_mcp.vault.filesystem import FilesystemVault, sha256_text
from video_knowledge_mcp.vault.markdown import (
    extract_wikilinks,
    insert_in_section,
    remove_section,
    wikilink,
)
from video_knowledge_mcp.vault.paths import VaultPaths, safe_filename


@pytest.fixture
def fs(vault: Path, tmp_path: Path) -> FilesystemVault:
    return FilesystemVault(vault, tmp_path / "locks", [".obsidian", "Private"])


def _code(exc_info: pytest.ExceptionInfo[VideoKnowledgeError]) -> ErrorCode:
    return exc_info.value.code


def _symlink(link: Path, target: Path, *, is_dir: bool = False) -> None:
    """Create a symlink, or skip: Windows needs Developer Mode or admin rights for it."""
    try:
        link.symlink_to(target, target_is_directory=is_dir)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:  # ERROR_PRIVILEGE_NOT_HELD
            pytest.skip("symlinks need Developer Mode or admin rights on Windows")
        raise


# ----------------------------------------------------------------- names
@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Memoria: agentes / LLM?", "Memoria agentes LLM"),
        ("[[Link]] #tag ^block | pipe", "Link tag block pipe"),
        ("  ..Dots..  ", "Dots"),
        ("", "Untitled"),
        ("con", "Untitled con"),
        ("Árbol de decisión", "Árbol de decisión"),
    ],
)
def test_safe_filename(title: str, expected: str) -> None:
    assert safe_filename(title) == expected


def test_safe_filename_truncates_on_word_boundary() -> None:
    name = safe_filename("palabra " * 40, max_length=50)
    assert len(name) <= 50
    assert not name.endswith(" ")
    assert name.split()[-1] == "palabra"


# ----------------------------------------------------------------- paths
@pytest.mark.parametrize(
    "rel",
    [
        "/etc/passwd.md",
        "C:/x.md",
        "../outside.md",
        "a/../../outside.md",
        "a\x00b.md",
        ".obsidian/app.md",
        ".git/config.md",
        ".trash/old.md",
        "notes/script.sh",
        "",
    ],
)
def test_paths_rejected(vault: Path, rel: str) -> None:
    with pytest.raises(VideoKnowledgeError) as exc_info:
        VaultPaths(vault).resolve(rel)
    assert _code(exc_info) == ErrorCode.PATH_REJECTED


def test_paths_normalize_backslashes_and_dots(vault: Path) -> None:
    paths = VaultPaths(vault)
    assert paths.resolve("./a\\b/./c.md") == vault.resolve() / "a" / "b" / "c.md"


def test_symlinked_folder_outside_vault_is_rejected(vault: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    _symlink(vault / "escape", outside, is_dir=True)
    with pytest.raises(VideoKnowledgeError) as exc_info:
        VaultPaths(vault).resolve("escape/new/note.md", for_write=True)
    assert _code(exc_info) == ErrorCode.PATH_REJECTED


def test_symlinked_note_outside_vault_is_rejected(vault: Path, tmp_path: Path) -> None:
    secret = tmp_path / "secret.md"
    secret.write_text("secret")
    _symlink(vault / "link.md", secret)
    with pytest.raises(VideoKnowledgeError):
        VaultPaths(vault).resolve("link.md")


def test_never_writes_through_internal_symlink(vault: Path) -> None:
    (vault / "real.md").write_text("x")
    _symlink(vault / "alias.md", vault / "real.md")
    paths = VaultPaths(vault)
    assert paths.resolve("alias.md").name == "alias.md"  # reading is fine
    with pytest.raises(VideoKnowledgeError):
        paths.resolve("alias.md", for_write=True)


def test_lock_dir_inside_vault_is_refused(vault: Path) -> None:
    with pytest.raises(VideoKnowledgeError) as exc_info:
        FilesystemVault(vault, vault / "state" / "locks")
    assert _code(exc_info) == ErrorCode.VAULT_NOT_CONFIGURED


# ----------------------------------------------------------- frontmatter
def test_frontmatter_roundtrip() -> None:
    props = {"title": "Nota: con dos puntos", "tags": ["a", "b"], "empty": None, "n": 3}
    text = frontmatter.compose(props, "\n# Body\n")
    parsed, body, has = frontmatter.split(text)
    assert has
    assert parsed == {"title": "Nota: con dos puntos", "tags": ["a", "b"], "n": 3}
    assert body.strip() == "# Body"


def test_frontmatter_absent_and_invalid() -> None:
    assert frontmatter.split("# Just a note\n") == ({}, "# Just a note\n", False)
    with pytest.raises(frontmatter.FrontmatterError):
        frontmatter.split("---\ntitle: [unclosed\n---\nbody\n")


# -------------------------------------------------------------- markdown
def test_extract_wikilinks_skips_code_and_escapes() -> None:
    text = (
        "See [[Alpha]] and [[Beta|b]] and ![[Gamma#Part]].\n"
        "`[[NotInline]]` \\[\\[Escaped\\]\\]\n"
        "```\n[[NotFenced]]\n```\n"
    )
    assert extract_wikilinks(text) == ["Alpha", "Beta", "Gamma"]


def test_wikilink_display() -> None:
    assert wikilink("Folder/Note.md", "Note") == "[[Folder/Note]]"
    assert wikilink("Note", "Otro título") == "[[Note|Otro título]]"


def test_insert_in_section_creates_appends_and_dedupes() -> None:
    original = "---\ntitle: X\n---\n\n# X\n\nTexto manual.\n\n## Otra\n\nMás texto.\n"
    heading = "Vídeos y documentos relacionados"
    first = insert_in_section(
        original, heading, "- [[Video A]] — `extends`", dedupe_target="Video A"
    )
    assert first is not None
    assert first.startswith(original.rstrip("\n"))  # nothing before was touched
    assert first.endswith(f"## {heading}\n\n- [[Video A]] — `extends`\n")
    second = insert_in_section(
        first, heading, "- [[Video B]] — `supports`", dedupe_target="Video B"
    )
    assert second is not None
    assert second.endswith("- [[Video A]] — `extends`\n- [[Video B]] — `supports`\n")
    assert (
        insert_in_section(second, heading, "- [[Video A]] again", dedupe_target="Video A") is None
    )
    typed = insert_in_section(
        second,
        heading,
        "- [[Video A]] — `contradicts`",
        dedupe_target="Video A",
        dedupe_marker="`contradicts`",
    )
    assert typed is not None
    assert typed.endswith("- [[Video A]] — `contradicts`\n")
    repeated = insert_in_section(
        typed,
        heading,
        "- [[Video A]] — `extends` x",
        dedupe_target="Video A",
        dedupe_marker="`extends`",
    )
    assert repeated is None


def test_insert_in_section_keeps_following_sections_and_crlf() -> None:
    text = (
        "# X\r\n\r\n## Vídeos y documentos relacionados\r\n\r\n- [[A]]\r\n\r\n"
        "## Notas\r\n\r\nFin.\r\n"
    )
    result = insert_in_section(
        text, "Vídeos y documentos relacionados", "- [[B]]", dedupe_target="B"
    )
    assert result == (
        "# X\r\n\r\n## Vídeos y documentos relacionados\r\n\r\n- [[A]]\r\n- [[B]]\r\n\r\n"
        "## Notas\r\n\r\nFin.\r\n"
    )


def test_remove_section() -> None:
    text = "## Intro\n\nA\n\n## Fuente\n\n- x\n\n## Final\n\nB\n"
    assert remove_section(text, "Fuente") == "## Intro\n\nA\n\n## Final\n\nB\n"


# ------------------------------------------------------------ filesystem
async def test_create_never_overwrites(fs: FilesystemVault, vault: Path) -> None:
    path = await fs.create_note("01 - Sources/Nota.md", "uno\n")
    assert path == "01 - Sources/Nota.md"
    with pytest.raises(VideoKnowledgeError) as exc_info:
        await fs.create_note("01 - Sources/Nota.md", "dos\n")
    assert _code(exc_info) == ErrorCode.NOTE_EXISTS
    assert (vault / path).read_text() == "uno\n"
    assert not [p for p in (vault / "01 - Sources").iterdir() if p.name.startswith(".vk-")]


async def test_replace_requires_expected_hash(fs: FilesystemVault, vault: Path) -> None:
    await fs.create_note("n.md", "v1\n")
    with pytest.raises(VideoKnowledgeError) as exc_info:
        await fs.replace_note("n.md", "v2\n", expected_sha256=sha256_text("other"))
    assert _code(exc_info) == ErrorCode.CONFLICT
    assert (vault / "n.md").read_text() == "v1\n"
    await fs.replace_note("n.md", "v2\n", expected_sha256=sha256_text("v1\n"))
    assert (vault / "n.md").read_text() == "v2\n"


async def test_delete_created_note_only_when_untouched(fs: FilesystemVault, vault: Path) -> None:
    await fs.create_note("a.md", "mine\n")
    (vault / "a.md").write_text("edited by the user\n")
    await fs.delete_created_note("a.md", expected_sha256=sha256_text("mine\n"))
    assert (vault / "a.md").exists()
    await fs.delete_created_note("a.md", expected_sha256=sha256_text("edited by the user\n"))
    assert not (vault / "a.md").exists()


async def test_concurrent_creates_have_one_winner(fs: FilesystemVault) -> None:
    import asyncio

    results = await asyncio.gather(
        *(fs.create_note("race.md", f"{i}\n") for i in range(5)), return_exceptions=True
    )
    assert sum(isinstance(r, str) for r in results) == 1
    assert all(
        isinstance(r, VideoKnowledgeError) and r.code == ErrorCode.NOTE_EXISTS
        for r in results
        if not isinstance(r, str)
    )


def test_iter_note_paths_skips_protected_and_escaping(
    fs: FilesystemVault, vault: Path, tmp_path: Path
) -> None:
    (vault / "a.md").write_text("a")
    (vault / "sub").mkdir()
    (vault / "sub" / "b.md").write_text("b")
    (vault / "sub" / "img.png").write_bytes(b"x")
    (vault / ".obsidian" / "c.md").write_text("c")
    (vault / "Private").mkdir()
    (vault / "Private" / "d.md").write_text("d")
    outside = tmp_path / "outside.md"
    outside.write_text("o")
    try:
        os.symlink(outside, vault / "escape.md")
    except OSError as exc:  # Windows without Developer Mode: still check the rest
        if getattr(exc, "winerror", None) != 1314:
            raise
    assert sorted(fs.iter_note_paths()) == ["a.md", "sub/b.md"]


def test_read_note_with_invalid_frontmatter(fs: FilesystemVault, vault: Path) -> None:
    (vault / "bad.md").write_text("---\ntitle: [x\n---\nbody\n")
    note = fs.read_note("bad.md")
    assert not note.frontmatter_valid
    assert note.properties == {}
    with pytest.raises(VideoKnowledgeError) as exc_info:
        fs.read_note("missing.md")
    assert _code(exc_info) == ErrorCode.NOTE_NOT_FOUND


# ----------------------------------------------------------------- index
def test_index_resolution_and_links(fs: FilesystemVault, vault: Path) -> None:
    (vault / "Knowledge" / "AI").mkdir(parents=True)
    (vault / "Knowledge" / "AI" / "Agent Memory.md").write_text(
        "---\ntitle: Agent Memory\naliases: [Memoria de agentes]\ntype: concept\n---\n# AM\n"
    )
    (vault / "Proyectos").mkdir()
    (vault / "Proyectos" / "Index.md").write_text("# Index\n[[Agent Memory]]\n")
    (vault / "Index.md").write_text("---\ntitle: Índice general\n---\n", encoding="utf-8")
    index = VaultIndex(fs)
    index.refresh()
    assert [r.path for r in index.resolve("memoria de AGENTES")] == ["Knowledge/AI/Agent Memory.md"]
    assert [r.path for r in index.resolve("[[Agent Memory|x]]")] == ["Knowledge/AI/Agent Memory.md"]
    assert [r.path for r in index.resolve("indice general")] == ["Index.md"]
    assert len(index.resolve("Index")) == 2  # ambiguous stem
    assert index.link_for("Proyectos/Index.md") == "[[Proyectos/Index]]"
    assert index.link_for("Knowledge/AI/Agent Memory.md") == "[[Agent Memory]]"
    inbound = index.inbound_links("Knowledge/AI/Agent Memory.md")
    assert [r.path for r in inbound] == ["Proyectos/Index.md"]


def test_index_refresh_is_incremental(fs: FilesystemVault, vault: Path) -> None:
    note = vault / "n.md"
    note.write_text("---\ntitle: Uno\n---\n")
    index = VaultIndex(fs)
    index.refresh()
    assert index.get("n.md").title == "Uno"
    note.write_text("---\ntitle: Dos\n---\n")
    os.utime(note, (note.stat().st_atime, note.stat().st_mtime + 5))
    index.refresh()
    assert index.get("n.md").title == "Dos"
    note.unlink()
    index.refresh()
    assert index.get("n.md") is None


def test_fold() -> None:
    assert fold("  Memoria  de AGENTES ") == fold("memoria de agentes")
    assert fold("Árbol") == "arbol"


def test_set_scalar_is_a_minimal_edit() -> None:
    text = "---\r\ntitle: X\r\nreview_status: pending\r\ntags:\r\n  - a\r\n---\r\nbody\r\n"
    assert frontmatter.set_scalar(text, "review_status", "reviewed") == text.replace(
        "pending", "reviewed"
    )
    assert frontmatter.set_scalar(text, "tags", "x") is None  # block value
    assert frontmatter.set_scalar(text, "missing", "x") is None
    assert frontmatter.set_scalar("no frontmatter\n", "title", "x") is None
    with pytest.raises(ValueError):
        frontmatter.set_scalar(text, "bad key", "x")


def test_dashboard_is_created_once(settings, vault: Path) -> None:
    import yaml

    from video_knowledge_mcp.vault.dashboard import ensure_dashboard

    rel = ensure_dashboard(settings)
    assert rel == "Dashboards/Video Library.base"
    assert b"\r\n" not in (vault / rel).read_bytes()  # same bytes on every OS
    data = yaml.safe_load((vault / rel).read_text(encoding="utf-8"))
    names = [v["name"] for v in data["views"]]
    assert "Pendientes de revisión" in names and "Posibles contradicciones" in names
    (vault / rel).write_text("custom\n", encoding="utf-8")
    assert ensure_dashboard(settings) is None
    assert (vault / rel).read_text(encoding="utf-8") == "custom\n"


def test_frontmatter_never_emits_yaml_aliases() -> None:
    from datetime import date

    today = date(2026, 12, 2)
    text = frontmatter.dump({"created_at": today, "updated_at": today, "a": ["x"], "b": ["x"]})
    assert "&" not in text and "*" not in text
    assert "created_at: 2026-12-02\nupdated_at: 2026-12-02\n" in text


# ------------------------------------------------- verifier regressions
def test_symlink_into_protected_folder_is_rejected(vault: Path) -> None:
    _symlink(vault / "toobs", vault / ".obsidian", is_dir=True)
    with pytest.raises(VideoKnowledgeError):
        VaultPaths(vault).resolve("toobs/x.md", for_write=True)
    (vault / ".obsidian" / "app.md").write_text("x")
    _symlink(vault / "app-link.md", vault / ".obsidian" / "app.md")
    with pytest.raises(VideoKnowledgeError):
        VaultPaths(vault).resolve("app-link.md")


@pytest.mark.parametrize(
    "rel", [".Obsidian/x.md", ".OBSIDIAN/x.md", ".obsidian /x.md", "n/.git/x.md"]
)
def test_protected_folders_case_and_depth(vault: Path, rel: str) -> None:
    with pytest.raises(VideoKnowledgeError):
        VaultPaths(vault).resolve(rel, for_write=True)


def test_safe_filename_limits_bytes() -> None:
    assert len(safe_filename("é" * 130).encode()) <= 200
    assert len(safe_filename("漢" * 120).encode()) <= 200


def test_set_list_replaces_only_the_block_of_that_key() -> None:
    text = "---\ntitle: 'Hola: mundo'\ntopics:\n  - AI\n  - Data\ntags: [a]\n---\nBody\n"
    updated = frontmatter.set_list(text, "topics", ["[[AI]]", "Data"])
    assert (
        updated == "---\ntitle: 'Hola: mundo'\ntopics:\n- '[[AI]]'\n- Data\ntags: [a]\n---\nBody\n"
    )


def test_set_list_replaces_a_flow_list_and_appends_a_missing_key() -> None:
    flow = frontmatter.set_list("---\ntopics: [AI]\n---\nB\n", "topics", ["[[AI]]"])
    assert flow == "---\ntopics:\n- '[[AI]]'\n---\nB\n"
    added = frontmatter.set_list("---\ntype: concept\n---\nB\n", "topics", ["[[AI]]"])
    assert added == "---\ntype: concept\ntopics:\n- '[[AI]]'\n---\nB\n"
    assert frontmatter.set_list("No frontmatter\n", "topics", ["x"]) is None
    assert frontmatter.set_list("---\nunclosed: 1\n", "topics", ["x"]) is None


@pytest.mark.parametrize(
    "text",
    [
        "---\ntopics: [a,\n  b]\nz: 1\n---\nb\n",
        '---\ntopics: "a\n  b"\nz: 1\n---\nb\n',
        "---\ntopics: foo\n  bar baz\nz: 1\n---\nb\n",
    ],
)
def test_set_list_consumes_continuation_lines_of_multiline_values(text: str) -> None:
    props, _, valid = frontmatter.split(frontmatter.set_list(text, "topics", ["[[AI]]"]))
    assert valid and props == {"topics": ["[[AI]]"], "z": 1}


def test_set_list_keeps_crlf_and_refuses_results_that_change_other_keys() -> None:
    crlf = frontmatter.set_list("---\r\ntopics: [a]\r\nz: 1\r\n---\r\nb\r\n", "topics", ["x"])
    assert crlf == "---\r\ntopics:\r\n- x\r\nz: 1\r\n---\r\nb\r\n"
    # Not valid YAML to begin with: never rewritten.
    assert frontmatter.set_list("---\ntopics: [a\nz: 1\n---\nb\n", "topics", ["x"]) is None
