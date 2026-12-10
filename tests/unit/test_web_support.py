from pathlib import Path

import pytest

from tests.fakes import make_fake_binary
from video_knowledge_mcp.doctor import collect_checks, init_vault
from video_knowledge_mcp.errors import Stage
from video_knowledge_mcp.procs import run_command
from video_knowledge_mcp.settings import Settings

READ_STDIN = "import sys\nsys.stdout.write(repr(sys.stdin.read()))\n"


async def test_stdin_is_empty_when_no_input_is_given(tmp_path: Path) -> None:
    binary = make_fake_binary(tmp_path, "reader", READ_STDIN)
    result = await run_command([str(binary)], timeout=10, stage=Stage.EXTRACTION)
    assert result.returncode == 0
    assert result.stdout_text == "''"


async def test_input_bytes_reach_the_child_stdin(tmp_path: Path) -> None:
    binary = make_fake_binary(tmp_path, "reader", READ_STDIN)
    payload = "café\n<p>x</p>".encode()
    result = await run_command([str(binary)], timeout=10, stage=Stage.EXTRACTION, input=payload)
    assert result.stdout_text == repr("café\n<p>x</p>")


def make_settings(vault: Path, **web: object) -> Settings:
    return Settings.model_validate({"vault": {"path": str(vault)}, "web": web})


async def defuddle_check(settings: Settings):
    return next(c for c in await collect_checks(settings) if c.name == "defuddle")


async def test_doctor_ok_with_path_and_version(tmp_path: Path, vault: Path) -> None:
    binary = make_fake_binary(tmp_path, "defuddle", "print('0.19.13')\n")
    check = await defuddle_check(make_settings(vault, defuddle_binary=str(binary)))
    assert check.level == "ok"
    assert str(binary) in check.detail
    assert "0.19.13" in check.detail


async def test_doctor_warns_never_fails_when_defuddle_is_missing(
    tmp_path: Path, vault: Path
) -> None:
    check = await defuddle_check(make_settings(vault, defuddle_binary=str(tmp_path / "nope")))
    assert check.level == "warn"
    assert "npm install -g defuddle" in check.detail
    assert "web articles unavailable" in check.detail


async def test_doctor_is_ok_when_web_is_disabled(tmp_path: Path, vault: Path) -> None:
    settings = make_settings(vault, enabled=False, defuddle_binary=str(tmp_path / "nope"))
    check = await defuddle_check(settings)
    assert check.level == "ok"
    assert "disabled" in check.detail


def test_init_vault_creates_web_sources_dir(vault: Path, tmp_path: Path) -> None:
    settings = Settings.model_validate(
        {"vault": {"path": str(vault)}, "storage": {"state_db": str(tmp_path / "s.db")}}
    )
    assert init_vault(settings) == 0
    assert (vault / "Sources" / "Web").is_dir()


def test_web_settings_defaults_and_bounds() -> None:
    web = Settings().web
    assert (web.enabled, web.defuddle_binary, web.node_binary) == (True, "defuddle", "node")
    assert (web.timeout_seconds, web.max_page_mb, web.max_redirects) == (20, 5, 5)
    assert (web.extract_timeout_seconds, web.min_words) == (60, 150)
    assert "Chrome" in web.user_agent
    assert Settings().vault.web_sources_dir == "Sources/Web"
    for bad in (
        {"max_page_mb": 0},
        {"max_page_mb": 51},
        {"max_redirects": 11},
        {"timeout_seconds": 1},
    ):
        with pytest.raises(ValueError):
            Settings.model_validate({"web": bad})


def test_web_binaries_expand_home() -> None:
    web = Settings.model_validate({"web": {"defuddle_binary": "~/bin/defuddle"}}).web
    assert not web.defuddle_binary.startswith("~")


def test_example_config_parses() -> None:
    import tomllib

    text = (Path(__file__).parents[2] / "examples" / "config.example.toml").read_text()
    data = tomllib.loads(text)
    assert data["vault"]["web_sources_dir"] == "Sources/Web"
    Settings.model_validate(data)


async def pdftotext_check(settings: Settings):
    return next(c for c in await collect_checks(settings) if c.name == "pdftotext")


async def test_doctor_reports_pdftotext(tmp_path: Path, vault: Path) -> None:
    binary = make_fake_binary(
        tmp_path, "pdftotext", "import sys\nsys.stderr.write('pdftotext version 26.11.0\\n')\n"
    )
    check = await pdftotext_check(make_settings(vault, pdftotext_binary=str(binary)))
    assert check.level == "ok"
    assert "26.11.0" in check.detail


async def test_doctor_warns_when_pdftotext_is_missing(tmp_path: Path, vault: Path) -> None:
    check = await pdftotext_check(make_settings(vault, pdftotext_binary=str(tmp_path / "nope")))
    assert check.level == "warn"
    assert "PDFs unavailable" in check.detail and "poppler" in check.detail
