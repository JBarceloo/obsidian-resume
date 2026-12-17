"""Markdown helpers: wikilinks, headings and managed-section insertion."""

from __future__ import annotations

import re

_WIKILINK = re.compile(r"(?<!\\)!?\[\[([^\[\]|#^]+?)(?:#[^\[\]|]*)?(?:\|([^\[\]]*))?\]\]")
_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_FENCE = re.compile(r"^\s*(```|~~~)")
_DISPLAY_UNSAFE = re.compile(r"[\[\]|\r\n]+")


def extract_wikilinks(text: str) -> list[str]:
    """Return link targets (without alias/heading) in order of appearance, skipping code."""
    targets: list[str] = []
    in_fence = False
    for line in text.splitlines():
        if _FENCE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        for match in _WIKILINK.finditer(re.sub(r"`[^`]*`", "", line)):
            target = match.group(1).strip()
            if target:
                targets.append(target)
    return targets


def wikilink(target: str, display: str | None = None) -> str:
    """Build ``[[target|display]]``; ``target`` is a stem or a path without ``.md``."""
    target = target.removesuffix(".md")
    if display:
        display = re.sub(r"\s+", " ", _DISPLAY_UNSAFE.sub(" ", display)).strip()
    if display and display != target and display != target.rsplit("/", 1)[-1]:
        return f"[[{target}|{display}]]"
    return f"[[{target}]]"


def headings(text: str) -> list[tuple[int, str]]:
    result: list[tuple[int, str]] = []
    in_fence = False
    for line in text.splitlines():
        if _FENCE.match(line):
            in_fence = not in_fence
            continue
        match = None if in_fence else _HEADING.match(line)
        if match:
            result.append((len(match.group(1)), match.group(2).strip()))
    return result


def _newline(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


def insert_in_section(
    text: str, heading: str, line: str, *, dedupe_target: str, dedupe_marker: str | None = None
) -> str | None:
    """Append ``line`` to the ``## heading`` section, creating it at the end if absent.

    Returns ``None`` (no change needed) when a line of the section already links
    to ``dedupe_target`` (and contains ``dedupe_marker``, when given, e.g. the
    relation type). Nothing outside the managed section is modified.
    """
    nl = _newline(text)
    lines = text.split(nl)
    start = None
    in_fence = False
    for index, current in enumerate(lines):
        if _FENCE.match(current):
            in_fence = not in_fence
            continue
        match = None if in_fence else _HEADING.match(current)
        if match and match.group(2).strip().casefold() == heading.casefold():
            start = index
            break

    if start is None:
        body = text.rstrip("\r\n")
        separator = nl * 2 if body else ""
        return f"{body}{separator}## {heading}{nl}{nl}{line}{nl}"

    level = len(_HEADING.match(lines[start]).group(1))  # type: ignore[union-attr]
    end = len(lines)
    in_fence = False
    for index in range(start + 1, len(lines)):
        if _FENCE.match(lines[index]):
            in_fence = not in_fence
            continue
        match = None if in_fence else _HEADING.match(lines[index])
        if match and len(match.group(1)) <= level:
            end = index
            break
    section = lines[start + 1 : end]
    wanted = dedupe_target.removesuffix(".md").casefold()
    for existing in section:
        if dedupe_marker and dedupe_marker not in existing:
            continue
        for target in extract_wikilinks(existing):
            if target.casefold() == wanted or target.casefold().endswith("/" + wanted):
                return None
    # Insert after the last non-empty line of the section.
    insert_at = end
    while insert_at > start + 1 and not lines[insert_at - 1].strip():
        insert_at -= 1
    if insert_at == start + 1:
        new_lines = [
            *lines[: start + 1],
            "",
            line,
            *([""] if end < len(lines) else []),
            *lines[end:],
        ]
    else:
        new_lines = [*lines[:insert_at], line, *lines[insert_at:]]
    result = nl.join(new_lines)
    if not result.endswith(nl):
        result += nl
    return result


def remove_section(text: str, heading: str) -> str:
    """Remove a level-2 ``## heading`` section (used on agent-provided bodies only)."""
    lines = text.splitlines()
    out: list[str] = []
    skipping = False
    in_fence = False
    for line in lines:
        if _FENCE.match(line):
            in_fence = not in_fence
        match = None if in_fence or _FENCE.match(line) else _HEADING.match(line)
        if match and len(match.group(1)) <= 2:
            skipping = match.group(2).strip().casefold() == heading.casefold()
            if skipping:
                continue
        if not skipping:
            out.append(line)
    return "\n".join(out).strip() + "\n"
