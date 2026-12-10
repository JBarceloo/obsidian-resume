from video_knowledge_mcp.web.x_article import article_markdown

LINK = {"type": "LINK", "mutability": "Mutable", "data": {"url": "https://doi.org/10.1/x"}}
MEDIA = {"type": "MEDIA", "mutability": "Immutable", "data": {"mediaItems": []}}


def block(kind: str, text: str, ranges: list[dict] | None = None, styles=None) -> dict:
    return {
        "key": text[:4],
        "type": kind,
        "text": text,
        "data": {},
        "entityRanges": ranges or [],
        "inlineStyleRanges": styles or [],
    }


def test_blocks_become_markdown_and_images_are_skipped() -> None:
    content = {
        "blocks": [
            block(
                "unstyled",
                "One page, one day.",
                styles=[{"offset": 0, "length": 3, "style": "Bold"}],
            ),
            block("header-one", "1. Nobody can predict the market."),
            block("atomic", " ", [{"key": 0, "offset": 0, "length": 1}]),
            block("header-two", "Sources"),
            block("unordered-list-item", "First"),
            block("unordered-list-item", "Second"),
            block("ordered-list-item", "Alpha"),
            block("ordered-list-item", "Beta"),
            block("blockquote", "A quote"),
            block("code-block", "x = 1"),
            block("header-three", "Line\nbreak"),
        ],
        "entityMap": [{"key": "0", "value": MEDIA}],
    }
    assert article_markdown(content) == (
        "One page, one day.\n\n"
        "# 1. Nobody can predict the market.\n\n"
        "## Sources\n\n"
        "- First\n- Second\n\n"
        "1. Alpha\n2. Beta\n\n"
        "> A quote\n\n"
        "```\nx = 1\n```\n\n"
        "### Line break"
    )


def test_links_use_utf16_offsets_and_only_http_urls() -> None:
    # "Read the 😀 " is 12 UTF-16 code units: the emoji counts as two.
    content = {
        "blocks": [
            block("unstyled", "Read the 😀 study [here].", [{"key": 8, "offset": 12, "length": 5}]),
            block("unstyled", "Bad link", [{"key": 9, "offset": 0, "length": 3}]),
            block("unstyled", "Paren link", [{"key": 10, "offset": 0, "length": 5}]),
        ],
        "entityMap": [
            {"key": "8", "value": LINK},
            {"key": "9", "value": {"type": "LINK", "data": {"url": "javascript:alert(1)"}}},
            {"key": "10", "value": {"type": "LINK", "data": {"url": "https://a.example/x (1)"}}},
        ],
    }
    assert article_markdown(content) == (
        "Read the 😀 [study](https://doi.org/10.1/x) [here].\n\n"
        "Bad link\n\n"
        "[Paren](https://a.example/x%20%281%29) link"
    )


def test_entity_map_as_a_dict_and_missing_fields_are_tolerated() -> None:
    content = {
        "blocks": [
            {
                "type": "unstyled",
                "text": "Hola mundo",
                "entityRanges": [{"key": 0, "offset": 0, "length": 4}],
            },
            {"type": "unstyled"},
            "not a block",
        ],
        "entityMap": {"0": LINK},
    }
    assert article_markdown(content) == "[Hola](https://doi.org/10.1/x) mundo"
