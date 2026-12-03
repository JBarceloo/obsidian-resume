"""YAML frontmatter parsing and serialization."""

from __future__ import annotations

import re
from typing import Any

import yaml

_DELIMITER = "---"


class _NoAliasDumper(yaml.SafeDumper):
    """Safe dumper that never emits anchors/aliases (Obsidian does not resolve them)."""

    def ignore_aliases(self, data: Any) -> bool:
        return True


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
    body = yaml.dump(
        clean,
        Dumper=_NoAliasDumper,
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
        width=4096,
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


def set_scalar(text: str, key: str, value: str) -> str | None:
    """Replace one existing single-line ``key: value`` in the frontmatter block.

    Minimal, non-destructive edit: the rest of the note (including the YAML
    formatting the user chose) is untouched. Returns ``None`` when the note has
    no frontmatter or the key is absent or not a plain scalar line.
    """
    if not re.fullmatch(r"[A-Za-z0-9_-]+", key) or "\n" in value:
        raise ValueError("invalid frontmatter key or value")
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].rstrip("\r\n") != _DELIMITER:
        return None
    pattern = re.compile(rf"^{re.escape(key)}:[ \t]*(\S.*)?$")
    for index in range(1, len(lines)):
        stripped = lines[index].rstrip("\r\n")
        if stripped in (_DELIMITER, "..."):
            return None
        match = pattern.match(stripped)
        if match:
            following = lines[index + 1].rstrip("\r\n") if index + 1 < len(lines) else ""
            if match.group(1) is None and following.startswith((" ", "-")):
                return None  # block value (list/mapping): not a scalar
            ending = lines[index][len(stripped) :]
            rendered = yaml.safe_dump({key: value}, allow_unicode=True, width=4096).strip()
            lines[index] = rendered + ending
            return "".join(lines)
    return None


def set_list(text: str, key: str, values: list[str]) -> str | None:
    """Set ``key`` to a block list, touching only that key's lines.

    Replaces the key's existing value (block or flow list, scalar, multi-line value) or
    appends the key at the end of the frontmatter; the line ending of the note is kept.
    The result is re-parsed: if the frontmatter was not valid YAML, or any other key
    would change, nothing is rewritten and ``None`` is returned (also when the note has
    no closed frontmatter block).
    """
    if not re.fullmatch(r"[A-Za-z0-9_-]+", key):
        raise ValueError("invalid frontmatter key")
    try:
        before, _, has_block = split(text)
    except FrontmatterError:
        return None
    if not has_block:
        return None
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].rstrip("\r\n") != _DELIMITER:
        return None
    end = next(
        (i for i in range(1, len(lines)) if lines[i].rstrip("\r\n") in (_DELIMITER, "...")),
        None,
    )
    if end is None:
        return None
    newline = "\r\n" if lines[0].endswith("\r\n") else "\n"
    rendered = yaml.dump(
        {key: list(values)},
        Dumper=_NoAliasDumper,
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
        width=4096,
    ).replace("\n", newline)
    pattern = re.compile(rf"^{re.escape(key)}:(?:[ \t]+(\S.*))?$")
    updated = None
    for index in range(1, end):
        match = pattern.match(lines[index].rstrip("\r\n"))
        if not match:
            continue
        stop = index + 1
        # The value continues on indented lines (block items, wrapped flow lists,
        # multi-line strings) and, for a block value, on "- " items at column 0.
        continuation = (" ", "\t", "-") if match.group(1) is None else (" ", "\t")
        while stop < end and lines[stop].startswith(continuation):
            stop += 1
        updated = "".join([*lines[:index], rendered, *lines[stop:]])
        break
    if updated is None:
        last = lines[end - 1]
        if end > 1 and not last.endswith(("\n", "\r")):
            lines[end - 1] = last + newline
        updated = "".join([*lines[:end], rendered, *lines[end:]])
    try:
        after, _, _ = split(updated)
    except FrontmatterError:
        return None
    unchanged = {k: v for k, v in after.items() if k != key} == {
        k: v for k, v in before.items() if k != key
    }
    return updated if unchanged and after.get(key) == list(values) else None
