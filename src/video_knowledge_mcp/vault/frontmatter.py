"""YAML frontmatter parsing and serialization."""

from __future__ import annotations

from typing import Any

import yaml

_DELIMITER = "---"


class FrontmatterError(ValueError):
    pass


def split(text: str) -> tuple[dict[str, Any], str, bool]:
    """Return ``(properties, body, has_frontmatter)``.

    Raises :class:`FrontmatterError` when a frontmatter block exists but is not
    valid YAML mapping; callers must then avoid rewriting the note.
    """
    normalized = text.lstrip("﻿")
    lines = normalized.splitlines(keepends=True)
    if not lines or lines[0].rstrip("\r\n") != _DELIMITER:
        return {}, normalized, False
    for index in range(1, len(lines)):
        if lines[index].rstrip("\r\n") in (_DELIMITER, "..."):
            raw = "".join(lines[1:index])
            body = "".join(lines[index + 1 :])
            try:
                data = yaml.safe_load(raw) if raw.strip() else {}
            except yaml.YAMLError as exc:
                raise FrontmatterError(f"invalid YAML frontmatter: {exc}") from exc
            if data is None:
                data = {}
            if not isinstance(data, dict):
                raise FrontmatterError("frontmatter is not a mapping")
            return data, body, True
    return {}, normalized, False


def dump(properties: dict[str, Any]) -> str:
    """Serialize properties as an Obsidian frontmatter block (with delimiters)."""
    clean = {k: v for k, v in properties.items() if v is not None and v != [] and v != ""}
    body = yaml.safe_dump(
        clean, allow_unicode=True, sort_keys=False, default_flow_style=False, width=4096
    )
    return f"{_DELIMITER}\n{body}{_DELIMITER}\n"


def compose(properties: dict[str, Any], body: str) -> str:
    return dump(properties) + "\n" + body.lstrip("\n")


def as_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list | tuple):
        return [str(v) for v in value if v is not None and str(v).strip()]
    text = str(value).strip()
    return [text] if text else []
