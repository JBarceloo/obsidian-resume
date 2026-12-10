"""``upgrade-bases``: web articles and syntheses in the generated dashboard and topic hubs."""

import sys
from pathlib import Path

import pytest

from video_knowledge_mcp import cli
from video_knowledge_mcp.knowledge.topics import CONCEPTS_SECTION, SYNTHESES_SECTION
from video_knowledge_mcp.settings import Settings
from video_knowledge_mcp.vault.dashboard import (
    DASHBOARD_TEMPLATE,
    NEW_TYPE_FILTER,
    OLD_TYPE_FILTER,
    ensure_dashboard,
)

DASHBOARD = "Dashboards/Video Library.base"
OLD_DASHBOARD = DASHBOARD_TEMPLATE.replace(NEW_TYPE_FILTER, OLD_TYPE_FILTER)
OLD_HUB = (
    "---\ntype: topic\ntitle: AI\n---\n# AI\n\n## Artículos\n\n```base\nfilters:\n  and:\n"
    f"{OLD_TYPE_FILTER}    - 'file.hasLink(this.file)'\nviews:\n  - type: table\n"
    "    name: Artículos\n```\n\n" + CONCEPTS_SECTION
)
NEW_HUB = OLD_HUB.replace(OLD_TYPE_FILTER, NEW_TYPE_FILTER) + "\n" + SYNTHESES_SECTION
# A hub that already lists web articles but predates syntheses (the real vault).
FILTER_ONLY_HUB = OLD_HUB.replace(OLD_TYPE_FILTER, NEW_TYPE_FILTER)


@pytest.fixture
def run(settings: Settings, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    monkeypatch.setattr(cli, "load_settings", lambda _path: settings)

    def _run(*args: str) -> tuple[int, str]:
        code = cli.main(["upgrade-bases", *args])
        return code, capsys.readouterr().out

    return _run


def _write(vault: Path, rel: str, text: str) -> Path:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))
    return path


def test_templates_accept_both_article_types() -> None:
    from video_knowledge_mcp.knowledge.topics import _HUB_BODY

    for text in (DASHBOARD_TEMPLATE, _HUB_BODY):
        assert '"video-article"' in text and '"web-article"' in text
        assert NEW_TYPE_FILTER in text
    assert OLD_TYPE_FILTER not in DASHBOARD_TEMPLATE.replace(NEW_TYPE_FILTER, "")


def test_new_hub_lists_syntheses_last() -> None:
    import yaml

    from video_knowledge_mcp.knowledge.topics import TopicService

    hub = TopicService.render_hub("AI")
    assert hub.endswith(CONCEPTS_SECTION + "\n" + SYNTHESES_SECTION)
    block = SYNTHESES_SECTION.split("```base\n", 1)[1].split("```", 1)[0]
    data = yaml.safe_load(block)
    assert data["filters"]["and"] == ['type == "synthesis"', "file.hasLink(this.file)"]
    assert data["views"][0]["name"] == "Síntesis"


def test_hub_without_syntheses_gets_only_the_section_appended(run, vault: Path) -> None:
    hub = _write(vault, "Topics/AI.md", FILTER_ONLY_HUB)
    code, out = run("--dry-run")
    assert code == 0 and "Topics/AI.md: would upgrade" in out
    assert hub.read_bytes() == FILTER_ONLY_HUB.encode()
    code, out = run()
    assert code == 0 and "Topics/AI.md: upgraded" in out
    assert hub.read_bytes() == NEW_HUB.encode()
    code, out = run()
    assert "Topics/AI.md: up to date" in out
    assert hub.read_bytes() == NEW_HUB.encode()


def test_hub_with_a_changed_last_section_is_customized_untouched(run, vault: Path) -> None:
    custom = FILTER_ONLY_HUB + "\n## Mis notas\n\nTexto propio.\n"
    hub = _write(vault, "Topics/AI.md", custom)
    # The filter alone would be upgradable, but the file is skipped as a whole.
    old_custom = _write(vault, "Topics/Old.md", OLD_HUB + "\nTexto propio.\n")
    code, out = run()
    assert code == 0
    assert "Topics/AI.md: skipped (customized)" in out
    assert "Topics/Old.md: skipped (customized)" in out
    assert hub.read_bytes() == custom.encode()
    assert old_custom.read_bytes() == (OLD_HUB + "\nTexto propio.\n").encode()


def test_hub_with_its_own_syntheses_heading_is_up_to_date(run, vault: Path) -> None:
    own = FILTER_ONLY_HUB + "\n## Síntesis\n\n- [[Mi síntesis]]\n"
    hub = _write(vault, "Topics/AI.md", own)
    code, out = run()
    assert code == 0 and "Topics/AI.md: up to date" in out
    assert hub.read_bytes() == own.encode()


def test_hub_without_trailing_newline_gets_the_section(run, vault: Path) -> None:
    hub = _write(vault, "Topics/AI.md", FILTER_ONLY_HUB.rstrip("\n"))
    code, out = run()
    assert code == 0 and "Topics/AI.md: upgraded" in out
    assert hub.read_bytes() == NEW_HUB.encode()


def test_new_dashboard_lists_both_types_and_is_valid_yaml(settings: Settings, vault: Path) -> None:
    import yaml

    rel = ensure_dashboard(settings)
    assert rel == DASHBOARD
    data = yaml.safe_load((vault / rel).read_text(encoding="utf-8"))
    assert data["filters"]["and"][0] == {"or": ['type == "video-article"', 'type == "web-article"']}
    assert data["filters"]["and"][1] == 'file.ext == "md"'


def test_ensure_dashboard_never_overwrites_an_old_dashboard(
    settings: Settings, vault: Path
) -> None:
    _write(vault, DASHBOARD, OLD_DASHBOARD)
    assert ensure_dashboard(settings) is None
    assert (vault / DASHBOARD).read_text(encoding="utf-8") == OLD_DASHBOARD


def test_upgrades_old_dashboard_and_hub_changing_only_the_filter(run, vault: Path) -> None:
    dashboard = _write(vault, DASHBOARD, OLD_DASHBOARD)
    hub = _write(vault, "Topics/AI.md", OLD_HUB)
    code, out = run()
    assert code == 0
    assert f"{DASHBOARD}: upgraded" in out and "Topics/AI.md: upgraded" in out
    assert "upgraded 2 of 2 file(s)" in out
    assert dashboard.read_bytes() == DASHBOARD_TEMPLATE.encode()
    assert hub.read_bytes() == NEW_HUB.encode()
    assert dashboard.read_bytes().replace(NEW_TYPE_FILTER.encode(), OLD_TYPE_FILTER.encode()) == (
        OLD_DASHBOARD.encode()
    )


def test_dry_run_reports_and_writes_nothing(run, vault: Path) -> None:
    dashboard = _write(vault, DASHBOARD, OLD_DASHBOARD)
    hub = _write(vault, "Topics/AI.md", OLD_HUB)
    code, out = run("--dry-run")
    assert code == 0
    assert f"{DASHBOARD}: would upgrade" in out and "Topics/AI.md: would upgrade" in out
    assert "would upgrade 2 of 2 file(s)" in out
    assert dashboard.read_bytes() == OLD_DASHBOARD.encode()
    assert hub.read_bytes() == OLD_HUB.encode()


def test_second_run_is_idempotent_and_new_files_are_up_to_date(run, vault: Path, settings) -> None:
    ensure_dashboard(settings)
    _write(vault, "Topics/AI.md", OLD_HUB)
    _write(vault, "Topics/Data.md", NEW_HUB)
    first_code, first = run()
    assert first_code == 0
    assert f"{DASHBOARD}: up to date" in first and "Topics/Data.md: up to date" in first
    assert "Topics/AI.md: upgraded" in first
    snapshot = {p: p.read_bytes() for p in vault.rglob("*") if p.is_file()}
    code, out = run()
    assert code == 0
    assert out.count(": up to date") == 3 and "upgraded 0 of 3 file(s)" in out
    assert {p: p.read_bytes() for p in vault.rglob("*") if p.is_file()} == snapshot


def test_customized_files_are_skipped_untouched(run, vault: Path) -> None:
    custom_dash = OLD_DASHBOARD.replace(
        "'type == \"video-article\"'", '\'type == "video-article" && file.hasTag("x")\''
    )
    dashboard = _write(vault, DASHBOARD, custom_dash)
    hub = _write(vault, "Topics/AI.md", OLD_HUB.replace("video-article", "video-article-x"))
    # A note in Topics/ that is not a hub is not a target at all.
    other = _write(vault, "Topics/Notes.md", "---\ntype: concept\n---\n" + OLD_TYPE_FILTER)
    before = (dashboard.read_bytes(), hub.read_bytes(), other.read_bytes())
    code, out = run()
    assert code == 0
    assert f"{DASHBOARD}: skipped (customized)" in out
    assert "Topics/AI.md: skipped (customized)" in out
    assert "Topics/Notes.md" not in out
    assert (dashboard.read_bytes(), hub.read_bytes(), other.read_bytes()) == before


def test_missing_dashboard_is_reported_not_created(run, vault: Path) -> None:
    code, out = run()
    assert code == 0
    assert f"{DASHBOARD}: missing" in out
    assert not (vault / DASHBOARD).exists()


def test_concurrent_edit_is_a_conflict_and_not_clobbered(
    run, vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from video_knowledge_mcp.vault.filesystem import FilesystemVault

    hub = _write(vault, "Topics/AI.md", OLD_HUB)
    original = FilesystemVault.replace_note

    async def raced(self, rel, content, *, expected_sha256, suffixes=(".md",)):
        hub.write_bytes((OLD_HUB + "edited in Obsidian\n").encode())
        return await original(
            self, rel, content, expected_sha256=expected_sha256, suffixes=suffixes
        )

    monkeypatch.setattr(FilesystemVault, "replace_note", raced)
    code, out = run()
    assert code == 1
    assert "Topics/AI.md: conflict" in out
    assert hub.read_bytes() == (OLD_HUB + "edited in Obsidian\n").encode()


def test_crlf_hub_keeps_its_line_endings(run, vault: Path) -> None:
    hub = _write(vault, "Topics/Crlf.md", OLD_HUB.replace("\n", "\r\n"))
    code, out = run()
    assert code == 0
    assert "Topics/Crlf.md: upgraded" in out
    assert hub.read_bytes() == NEW_HUB.replace("\n", "\r\n").encode("utf-8")


def test_hub_with_invalid_utf8_is_skipped_untouched(run, vault: Path) -> None:
    raw = OLD_HUB.encode("utf-8").replace(b"# AI", b"# AI caf\xe9")
    hub = vault / "Topics" / "Bytes.md"
    hub.parent.mkdir(parents=True, exist_ok=True)
    hub.write_bytes(raw)
    code, out = run()
    assert code == 0
    assert "Topics/Bytes.md: skipped (not valid UTF-8)" in out
    assert hub.read_bytes() == raw


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need admin rights on Windows")
def test_dashboard_symlinked_outside_the_vault_is_reported_not_raised(
    run, vault: Path, tmp_path: Path
) -> None:
    outside = tmp_path / "outside.base"
    outside.write_bytes(OLD_DASHBOARD.encode("utf-8"))
    link = vault / DASHBOARD
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(outside)
    code, out = run()
    assert code == 1
    assert f"{DASHBOARD}: error" in out
    assert outside.read_bytes() == OLD_DASHBOARD.encode("utf-8")


def test_dashboard_resaved_by_obsidian_without_quotes_is_upgraded(run, vault: Path) -> None:
    unquoted_old = OLD_DASHBOARD.replace(
        OLD_TYPE_FILTER, '    - type == "video-article"\n'
    ).replace("    - 'file.ext == \"md\"'", '    - file.ext == "md"')
    dashboard = _write(vault, DASHBOARD, unquoted_old)
    code, out = run()
    assert code == 0
    assert f"{DASHBOARD}: upgraded" in out
    expected = unquoted_old.replace('    - type == "video-article"\n', NEW_TYPE_FILTER)
    assert dashboard.read_text(encoding="utf-8") == expected


def test_upgraded_dashboard_resaved_by_obsidian_is_up_to_date(run, vault: Path) -> None:
    normalized_new = DASHBOARD_TEMPLATE.replace("'", "")
    dashboard = _write(vault, DASHBOARD, normalized_new)
    code, out = run()
    assert code == 0
    assert f"{DASHBOARD}: up to date" in out
    assert dashboard.read_text(encoding="utf-8") == normalized_new


def test_nested_type_filter_does_not_count_as_the_generated_one(run, vault: Path) -> None:
    view_filter = "        - 'type == \"video-article\"'\n"
    with_view = OLD_DASHBOARD.replace("        - 'review_status == \"pending\"'\n", view_filter)
    assert view_filter in with_view
    dashboard = _write(vault, DASHBOARD, with_view)
    code, out = run()
    assert code == 0
    assert f"{DASHBOARD}: upgraded" in out
    assert dashboard.read_text(encoding="utf-8") == with_view.replace(
        OLD_TYPE_FILTER, NEW_TYPE_FILTER, 1
    )


@pytest.mark.parametrize("old_line", [OLD_TYPE_FILTER, '    - type == "video-article"\n'])
def test_old_filter_on_two_adjacent_lines_is_customized(run, vault: Path, old_line: str) -> None:
    doubled = OLD_DASHBOARD.replace(OLD_TYPE_FILTER, old_line + old_line)
    dashboard = _write(vault, DASHBOARD, doubled)
    code, out = run()
    assert code == 0
    assert f"{DASHBOARD}: skipped (customized)" in out
    assert dashboard.read_text(encoding="utf-8") == doubled
