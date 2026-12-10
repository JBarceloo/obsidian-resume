import json
from pathlib import Path

import pytest

from tests.fakes import make_fake_binary
from video_knowledge_mcp.errors import ErrorCode, Stage, VideoKnowledgeError
from video_knowledge_mcp.settings import WebSettings
from video_knowledge_mcp.web.extractor import DefuddleExtractor, inject_base, split_blocks

BODY = " ".join(f"word{i}" for i in range(200))


def fake_defuddle(
    directory: Path, payload: dict | str, *, returncode: int = 0, stderr: str = ""
) -> Path:
    text = payload if isinstance(payload, str) else json.dumps(payload)
    body = f"""
import sys, json
open({str(directory / "stdin.html")!r}, "wb").write(sys.stdin.buffer.read())
open({str(directory / "argv.json")!r}, "w").write(json.dumps(sys.argv[1:]))
sys.stderr.write({stderr!r})
sys.stdout.write({text!r})
sys.exit({returncode})
"""
    return make_fake_binary(directory, "defuddle", body)


def settings_for(binary: Path, **extra: object) -> WebSettings:
    return WebSettings(defuddle_binary=str(binary), **extra)


async def test_maps_defuddle_json_and_feeds_html_on_stdin(tmp_path: Path) -> None:
    binary = fake_defuddle(
        tmp_path,
        {
            "author": "Ada",
            "content": "<p>x</p>",
            "contentMarkdown": BODY,
            "description": "About x",
            "domain": "example.com",
            "language": "en",
            "published": "2024-12-19T00:00:00.000Z",
            "site": "Example",
            "title": "Hello",
            "wordCount": 200,
        },
    )
    page = await DefuddleExtractor(settings_for(binary)).extract(
        "<html><head><title>t</title></head><body>hi</body></html>", "https://example.com/a"
    )
    assert page.title == "Hello"
    assert page.author == "Ada"
    assert page.published_at == "2024-12-19"
    assert page.site_name == "Example"
    assert page.domain == "example.com"
    assert page.language == "en"
    assert page.description == "About x"
    assert page.word_count == 200
    assert page.markdown == BODY
    assert json.loads((tmp_path / "argv.json").read_text()) == ["parse", "-", "--json"]
    stdin = (tmp_path / "stdin.html").read_text(encoding="utf-8")
    assert '<head><base href="https://example.com/a"><title>' in stdin


async def test_empty_fields_become_none_and_offset_dates_are_normalized(tmp_path: Path) -> None:
    binary = fake_defuddle(
        tmp_path,
        {
            "author": "",
            "contentMarkdown": BODY,
            "description": " ",
            "language": "",
            "published": "2018-02-26T00:00:00+00:00",
            "site": "",
            "title": "T",
        },
    )
    page = await DefuddleExtractor(settings_for(binary)).extract("<p>x</p>", "https://e.com/")
    assert (page.author, page.description, page.language, page.site_name) == (None,) * 4
    assert page.domain is None
    assert page.published_at == "2018-02-26"
    assert (tmp_path / "stdin.html").read_text().startswith('<base href="https://e.com/">')


async def test_missing_published_is_none(tmp_path: Path) -> None:
    binary = fake_defuddle(tmp_path, {"contentMarkdown": BODY, "published": "", "title": "T"})
    page = await DefuddleExtractor(settings_for(binary)).extract("<p>x</p>", "https://e.com/")
    assert page.published_at is None


async def test_non_zero_exit_reports_stderr_tail(tmp_path: Path) -> None:
    binary = fake_defuddle(tmp_path, "", returncode=3, stderr="boom\nbad html")
    with pytest.raises(VideoKnowledgeError) as info:
        await DefuddleExtractor(settings_for(binary)).extract("<p>x</p>", "https://e.com/")
    assert info.value.code is ErrorCode.EXTRACTION_FAILED
    assert info.value.stage is Stage.EXTRACTION
    assert "bad html" in info.value.message


@pytest.mark.parametrize(
    "payload",
    ["not json", "[1]", json.dumps({"title": "T"}), json.dumps({"contentMarkdown": "  "})],
)
async def test_bad_json_or_missing_markdown(tmp_path: Path, payload: str) -> None:
    binary = fake_defuddle(tmp_path, payload)
    with pytest.raises(VideoKnowledgeError) as info:
        await DefuddleExtractor(settings_for(binary)).extract("<p>x</p>", "https://e.com/")
    assert info.value.code is ErrorCode.EXTRACTION_FAILED


async def test_too_few_words_is_unsupported_content(tmp_path: Path) -> None:
    binary = fake_defuddle(tmp_path, {"contentMarkdown": "just a few words", "title": "T"})
    with pytest.raises(VideoKnowledgeError) as info:
        await DefuddleExtractor(settings_for(binary)).extract("<p>x</p>", "https://e.com/")
    assert info.value.code is ErrorCode.UNSUPPORTED_CONTENT
    assert "JavaScript or a login" in info.value.message
    assert info.value.retryable is False


async def test_min_words_is_configurable(tmp_path: Path) -> None:
    binary = fake_defuddle(tmp_path, {"contentMarkdown": "just a few words", "title": "T"})
    page = await DefuddleExtractor(settings_for(binary, min_words=3)).extract(
        "<p>x</p>", "https://e.com/"
    )
    assert page.word_count == 4


async def test_missing_binary_mentions_npm_install(tmp_path: Path) -> None:
    extractor = DefuddleExtractor(WebSettings(defuddle_binary=str(tmp_path / "nope")))
    with pytest.raises(VideoKnowledgeError) as info:
        await extractor.extract("<p>x</p>", "https://e.com/")
    assert info.value.code is ErrorCode.DEPENDENCY_MISSING
    assert "npm install -g defuddle" in (info.value.recovery or "")


async def test_node_directory_is_prepended_to_path(tmp_path: Path) -> None:
    node_dir = tmp_path / "nodebin"
    node = make_fake_binary(node_dir, "node", "")
    body = (
        "import os, sys\n"
        f"open({str(tmp_path / 'path.txt')!r}, 'w').write(os.environ['PATH'])\n"
        "sys.stdin.read()\n"
        'print(\'{"contentMarkdown": "a b", "title": "T"}\')\n'
    )
    binary = make_fake_binary(tmp_path / "bin", "defuddle", body)
    settings = settings_for(binary, node_binary=str(node), min_words=1)
    await DefuddleExtractor(settings).extract("<p>x</p>", "https://e.com/")
    assert (tmp_path / "path.txt").read_text().split(":")[0] == str(node_dir)


def test_inject_base_variants() -> None:
    base = '<base href="https://e.com/a?x=1&amp;y=&quot;">'
    assert inject_base("<HEAD lang=x><title>t</title>", 'https://e.com/a?x=1&y="') == (
        "<HEAD lang=x>" + base + "<title>t</title>"
    )
    assert inject_base("<p>hi</p>", "https://e.com/") == '<base href="https://e.com/"><p>hi</p>'
    existing = '<head><BASE href="https://other/"></head>'
    assert inject_base(existing, "https://e.com/") == existing
    # <header> is not <head>
    assert inject_base("<header>x</header>", "https://e.com/").startswith("<base")


def test_split_blocks_keeps_fenced_code_intact() -> None:
    markdown = (
        "# Title\n\npara one\nline two\n\n\n```python\na = 1\n\nb = 2\n```\n\n"
        "~~~\nx\n\ny\n~~~\n\nlast"
    )
    assert split_blocks(markdown) == [
        "# Title",
        "para one\nline two",
        "```python\na = 1\n\nb = 2\n```",
        "~~~\nx\n\ny\n~~~",
        "last",
    ]


def test_split_blocks_edge_cases() -> None:
    assert split_blocks("") == []
    assert split_blocks("\n\n  \n") == []
    assert split_blocks("```\nunclosed\n\nstill code") == ["```\nunclosed\n\nstill code"]
    # a ~~~ line inside a ``` fence does not close it
    assert split_blocks("```\n~~~\n\nx\n```") == ["```\n~~~\n\nx\n```"]


async def test_impossible_published_date_is_none(tmp_path: Path) -> None:
    binary = fake_defuddle(tmp_path, {"contentMarkdown": BODY, "published": "2024-13-45"})
    page = await DefuddleExtractor(settings_for(binary)).extract("<p>x</p>", "https://e.com/")
    assert page.published_at is None


def test_split_blocks_shorter_inner_fence_does_not_close_the_outer_one() -> None:
    markdown = "````\n```\ncode\n\nmore\n```\n````\n\nafter"
    assert split_blocks(markdown) == ["````\n```\ncode\n\nmore\n```\n````", "after"]
