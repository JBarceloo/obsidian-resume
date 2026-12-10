"""Article extraction with the Defuddle CLI (HTML on stdin, never a URL)."""

from __future__ import annotations

import html as html_lib
import json
import os
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from ..errors import ErrorCode, Stage, VideoKnowledgeError
from ..procs import child_env, run_command, which
from ..settings import WebSettings

_HEAD_OPEN = re.compile(r"<head(?:\s[^>]*)?>", re.IGNORECASE)
_BASE_TAG = re.compile(r"<base[\s>/]", re.IGNORECASE)
_DATE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})")
_FENCE = re.compile(r"^\s{0,3}(`{3,}|~{3,})(.*)$")


@dataclass(frozen=True)
class ExtractedPage:
    title: str
    author: str | None
    published_at: str | None
    site_name: str | None
    domain: str | None
    language: str | None
    description: str | None
    word_count: int
    markdown: str


def inject_base(html: str, base_url: str) -> str:
    """Add ``<base href>`` so relative links resolve; an existing base wins."""
    if _BASE_TAG.search(html):
        return html
    tag = f'<base href="{html_lib.escape(base_url, quote=True)}">'
    head = _HEAD_OPEN.search(html)
    if head is None:
        return tag + html
    return html[: head.end()] + tag + html[head.end() :]


def _text(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _date(value: object) -> str | None:
    text = _text(value)
    match = _DATE.match(text) if text else None
    if not match:
        return None
    try:
        return date(*(int(part) for part in match.groups())).isoformat()
    except ValueError:
        return None


def _failure(message: str, recovery: str) -> VideoKnowledgeError:
    return VideoKnowledgeError(
        ErrorCode.EXTRACTION_FAILED, message, recovery=recovery, stage=Stage.EXTRACTION
    )


class DefuddleExtractor:
    def __init__(self, settings: WebSettings) -> None:
        self._settings = settings

    def _env(self) -> dict[str, str]:
        env = child_env()
        node = which(self._settings.node_binary)
        if node:
            # defuddle starts with `#!/usr/bin/env node`, so node must be on PATH.
            env["PATH"] = str(Path(node).parent) + os.pathsep + env.get("PATH", "")
        return env

    async def extract(self, html: str, base_url: str) -> ExtractedPage:
        settings = self._settings
        try:
            result = await run_command(
                [settings.defuddle_binary, "parse", "-", "--json"],
                input=inject_base(html, base_url).encode("utf-8"),
                timeout=settings.extract_timeout_seconds,
                stage=Stage.EXTRACTION,
                env=self._env(),
            )
        except VideoKnowledgeError as exc:
            if exc.code is ErrorCode.DEPENDENCY_MISSING:
                exc.recovery = (
                    "Install Defuddle with `npm install -g defuddle` (needs Node.js), or set "
                    "[web] defuddle_binary in config.toml, then run `video-knowledge-mcp doctor`."
                )
            raise
        if result.returncode != 0:
            raise _failure(
                f"Defuddle failed (exit {result.returncode}): {result.stderr_tail()}",
                "Retry; if it persists run `video-knowledge-mcp doctor`.",
            )
        try:
            data: Any = json.loads(result.stdout_text)
        except json.JSONDecodeError as exc:
            raise _failure(
                "Defuddle returned invalid JSON.", "Update Defuddle: npm install -g defuddle."
            ) from exc
        markdown = data.get("contentMarkdown") if isinstance(data, dict) else None
        if not isinstance(markdown, str) or not markdown.strip():
            raise _failure(
                "Defuddle returned no Markdown content.",
                "Update Defuddle (npm install -g defuddle) or try another page.",
            )
        words = len(markdown.split())
        if words < settings.min_words:
            raise VideoKnowledgeError(
                ErrorCode.UNSUPPORTED_CONTENT,
                f"No article text found ({words} words, minimum {settings.min_words}); "
                "the page may need JavaScript or a login.",
                recovery="Try a page with a full article, or lower [web] min_words.",
                stage=Stage.EXTRACTION,
            )
        return ExtractedPage(
            title=_text(data.get("title")) or "",
            author=_text(data.get("author")),
            published_at=_date(data.get("published")),
            site_name=_text(data.get("site")),
            domain=_text(data.get("domain")),
            language=_text(data.get("language")),
            description=_text(data.get("description")),
            word_count=words,
            markdown=markdown.strip(),
        )


def split_blocks(markdown: str) -> list[str]:
    """Split on blank lines; a fenced code block stays one block."""
    blocks: list[str] = []
    current: list[str] = []
    fence: str | None = None

    def flush() -> None:
        if current:
            blocks.append("\n".join(current).strip("\n").rstrip())
            current.clear()

    for line in markdown.splitlines():
        match = _FENCE.match(line)
        if fence is None:
            # A backtick in a backtick fence's info string makes it a paragraph.
            if match and not (match.group(1)[0] == "`" and "`" in match.group(2)):
                fence = match.group(1)
                current.append(line)
            elif line.strip():
                current.append(line)
            else:
                flush()
        else:
            current.append(line)
            # A closing fence uses the same character, is at least as long and has no info string.
            closer = match.group(1) if match else ""
            if (
                closer[:1] == fence[0]
                and len(closer) >= len(fence)
                and line.strip().strip(fence[0]) == ""
            ):
                fence = None
    flush()
    return [b for b in blocks if b.strip()]
