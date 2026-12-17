"""X Articles (long-form posts) as page text.

X serves articles only to its JavaScript app, so the text is read from the
public FxTwitter API, which returns the article in Draft.js form: a list of
typed blocks plus an entity map for links and media. This module turns those
blocks into plain Markdown; images are skipped.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

_HEADINGS = {"header-one": "#", "header-two": "##", "header-three": "###"}
_LIST_KINDS = {"unordered-list-item", "ordered-list-item"}
_LANGUAGE = re.compile(r"[a-z]{2,3}(?:-[A-Za-z0-9]{2,8})?")
_SCREEN_NAME = re.compile(r"^[A-Za-z0-9_]{1,30}$")


@dataclass(frozen=True)
class XArticle:
    canonical_url: str
    title: str
    author: str | None
    published_at: str | None
    language: str | None
    description: str | None
    markdown: str


def parse_article(data: Any) -> XArticle | None:
    """The article of an FxTwitter status response, or None for an ordinary post."""
    tweet = data.get("tweet") if isinstance(data, dict) else None
    article = tweet.get("article") if isinstance(tweet, dict) else None
    if not isinstance(article, dict):
        return None
    author = tweet.get("author") if isinstance(tweet.get("author"), dict) else {}
    name = _text(author.get("name"))
    screen = _text(author.get("screen_name"))
    status_id = _text(tweet.get("id"))
    canonical = (
        f"https://x.com/{screen}/status/{status_id}"
        if screen and status_id and _SCREEN_NAME.fullmatch(screen) and status_id.isdigit()
        else None
    )
    created = _text(article.get("created_at")) or ""
    language = _text(tweet.get("lang"))
    return XArticle(
        canonical_url=canonical or "",
        title=_text(article.get("title")) or (f"Artículo de @{screen}" if screen else "Artículo"),
        author=f"{name} (@{screen})"
        if name and screen
        else name or (f"@{screen}" if screen else None),
        published_at=created[:10] if re.fullmatch(r"\d{4}-\d{2}-\d{2}", created[:10]) else None,
        language=language if language and _LANGUAGE.fullmatch(language) else None,
        description=_text(article.get("preview_text")),
        markdown=article_markdown(article.get("content")),
    )


def article_markdown(content: Any) -> str:
    """Draft.js blocks to Markdown: headings, lists, quotes, code and links."""
    if not isinstance(content, dict):
        return ""
    entities = _entity_map(content.get("entityMap"))
    parts: list[str] = []
    previous: str | None = None
    number = 0
    code_lines: list[str] = []

    def flush_code() -> None:
        if code_lines:
            parts.append("```\n" + "\n".join(code_lines) + "\n```")
            code_lines.clear()

    for block in content.get("blocks") or []:
        if not isinstance(block, dict):
            continue
        kind = block.get("type") or "unstyled"
        raw = block.get("text") if isinstance(block.get("text"), str) else ""
        if kind == "code-block":
            code_lines.append(raw)
            previous = kind
            continue
        flush_code()
        if kind == "atomic" or not raw.strip():
            previous = None
            continue
        text = _with_links(raw, block.get("entityRanges"), entities)
        if kind in _HEADINGS:
            line = f"{_HEADINGS[kind]} {' '.join(text.split())}"
        elif kind == "unordered-list-item":
            line = f"- {text}"
        elif kind == "ordered-list-item":
            number = number + 1 if previous == kind else 1
            line = f"{number}. {text}"
        elif kind == "blockquote":
            line = "> " + text.replace("\n", "\n> ")
        else:
            line = text
        if kind in _LIST_KINDS and previous == kind:
            parts[-1] += "\n" + line
        else:
            parts.append(line)
        previous = kind
    flush_code()
    return "\n\n".join(parts)


def _entity_map(raw: Any) -> dict[str, dict[str, Any]]:
    if isinstance(raw, dict):
        items = raw.items()
    elif isinstance(raw, list):
        items = ((e.get("key"), e.get("value")) for e in raw if isinstance(e, dict))
    else:
        return {}
    return {str(key): value for key, value in items if key is not None and isinstance(value, dict)}


def _with_links(text: str, ranges: Any, entities: dict[str, dict[str, Any]]) -> str:
    """Wrap linked spans; Draft.js offsets count UTF-16 code units."""
    units = text.encode("utf-16-le")
    total = len(units) // 2

    def piece(start: int, end: int) -> str:
        return units[2 * start : 2 * end].decode("utf-16-le", errors="replace")

    spans: list[tuple[int, int, str]] = []
    for item in ranges if isinstance(ranges, list) else []:
        if not isinstance(item, dict):
            continue
        raw_key = item.get("key")
        if raw_key is None:
            continue
        entity = entities.get(str(raw_key), {})
        data = entity.get("data")
        url = (
            data.get("url")
            if isinstance(data, dict) and entity.get("type") == "LINK"
            else None
        )
        start, length = item.get("offset"), item.get("length")
        if (
            isinstance(url, str)
            and url.lower().startswith(("https://", "http://"))
            and isinstance(start, int)
            and isinstance(length, int)
            and start >= 0
            and length > 0
            and start + length <= total
        ):
            spans.append((start, start + length, url))
    out: list[str] = []
    position = 0
    for start, end, url in sorted(spans):
        if start < position:
            continue  # overlapping ranges: keep the first
        label = piece(start, end).replace("[", "\\[").replace("]", "\\]")
        out += [piece(position, start), f"[{label}]({quote(url, safe=':/?#&=%+@;,~!*$')})"]
        position = end
    out.append(piece(position, total))
    return "".join(out)


def _text(value: Any) -> str | None:
    if isinstance(value, (str, int)) and not isinstance(value, bool):
        value = str(value).strip()
        return value or None
    return None
