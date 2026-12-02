"""In-memory index of the vault, rebuilt incrementally from Markdown (mtime based).

Markdown is the only source of truth: titles, aliases, tags, typed relations and
source ids are all read from notes, so the index can always be rebuilt.
"""

from __future__ import annotations

import logging
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

from ..vault import frontmatter
from ..vault.filesystem import FilesystemVault
from ..vault.markdown import extract_wikilinks, headings, wikilink
from .relations import RELATION_TYPES

logger = logging.getLogger(__name__)

_MAX_BODY_CHARS = 200_000


def fold(text: str) -> str:
    """Case- and accent-insensitive comparison key."""
    decomposed = unicodedata.normalize("NFKD", text or "")
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return " ".join(stripped.casefold().split())


@dataclass
class NoteRecord:
    path: str
    stem: str
    title: str
    aliases: list[str]
    tags: list[str]
    note_type: str | None
    properties: dict[str, Any]
    headings: list[str]
    body: str
    links: list[str]
    mtime: float
    relations: dict[str, list[str]] = field(default_factory=dict)

    @property
    def folder(self) -> str:
        return str(PurePosixPath(self.path).parent)

    @property
    def names(self) -> list[str]:
        """All names a concept is known by (stem, title, aliases)."""
        seen: dict[str, str] = {}
        for name in (self.stem, self.title, *self.aliases):
            if name and fold(name) not in seen:
                seen[fold(name)] = name
        return list(seen.values())


class VaultIndex:
    def __init__(self, vault: FilesystemVault) -> None:
        self.vault = vault
        self._records: dict[str, NoteRecord] = {}

    # --------------------------------------------------------------- refresh
    def refresh(self) -> None:
        seen: set[str] = set()
        for rel in self.vault.iter_note_paths():
            seen.add(rel)
            try:
                mtime = (self.vault.root / rel).stat().st_mtime
            except OSError:
                continue
            current = self._records.get(rel)
            if current is not None and current.mtime == mtime:
                continue
            try:
                self._records[rel] = self._load(rel)
            except Exception:  # one unreadable note must not break the index
                logger.warning("could not index %s", rel, exc_info=True)
        for rel in set(self._records) - seen:
            del self._records[rel]

    def _load(self, rel: str) -> NoteRecord:
        note = self.vault.read_note(rel)
        props = note.properties if note.frontmatter_valid else {}
        stem = note.stem
        title = str(props.get("title") or stem).strip()
        tags = [t.lstrip("#") for t in frontmatter.as_list(props.get("tags"))]
        relations = {
            rel_type: [
                t for t in (_link_target(v) for v in frontmatter.as_list(props.get(rel_type))) if t
            ]
            for rel_type in RELATION_TYPES
            if props.get(rel_type)
        }
        body = note.body[:_MAX_BODY_CHARS]
        return NoteRecord(
            path=note.path,
            stem=stem,
            title=title,
            aliases=frontmatter.as_list(props.get("aliases")),
            tags=tags,
            note_type=str(props["type"]) if props.get("type") else None,
            properties=props,
            headings=[text for _, text in headings(body)],
            body=body,
            links=extract_wikilinks(note.text),
            mtime=note.mtime,
            relations=relations,
        )

    # ----------------------------------------------------------------- query
    def records(self) -> list[NoteRecord]:
        return list(self._records.values())

    def get(self, path: str) -> NoteRecord | None:
        return self._records.get(path) or self._records.get(f"{path}.md")

    def resolve(self, target: str) -> list[NoteRecord]:
        """Notes a link target or name refers to, most exact match first.

        Order: vault path (with or without ``.md``), file stem (how Obsidian
        resolves links), frontmatter title, alias.
        """
        target = (target or "").strip().removeprefix("[[").removesuffix("]]").split("|")[0]
        target = target.split("#")[0].strip()
        if not target:
            return []
        is_path = "/" in target or target.lower().endswith(".md")
        if is_path and (record := self.get(target)):
            return [record]
        key = fold(target.removesuffix(".md"))
        if "/" in target:
            by_path = [
                r
                for r in self._records.values()
                if fold(r.path.removesuffix(".md")).endswith("/" + key)
                or fold(r.path.removesuffix(".md")) == key
            ]
            if by_path:
                return by_path
        for attribute in ("stem", "title"):
            matches = [r for r in self._records.values() if fold(getattr(r, attribute)) == key]
            if matches:
                return matches
        return [r for r in self._records.values() if any(fold(a) == key for a in r.aliases)]

    def stem_is_unique(self, stem: str) -> bool:
        key = fold(stem)
        return sum(1 for r in self._records.values() if fold(r.stem) == key) <= 1

    def link_for(self, path: str, display: str | None = None) -> str:
        """Unambiguous wikilink to ``path``: the stem when unique, else the full path."""
        record = self.get(path)
        stem = record.stem if record else PurePosixPath(path).stem
        target = stem if self.stem_is_unique(stem) else path.removesuffix(".md")
        return wikilink(target, display)

    def find_by_source(
        self, platform: str, source_id: str, note_type: str = "video-article"
    ) -> list[NoteRecord]:
        return [
            r
            for r in self._records.values()
            if r.note_type == note_type
            and str(r.properties.get("source_platform")) == platform
            and str(r.properties.get("source_id")) == str(source_id)
        ]

    def inbound_links(self, path: str) -> list[NoteRecord]:
        record = self.get(path)
        if record is None:
            return []
        names = {fold(record.stem), fold(record.path.removesuffix(".md"))}
        return [
            r
            for r in self._records.values()
            if r.path != record.path and any(fold(link) in names for link in r.links)
        ]

    def tag_counts(self) -> Counter[str]:
        return Counter(tag for r in self._records.values() for tag in r.tags)


def _link_target(value: str) -> str | None:
    links = extract_wikilinks(value)
    if links:
        return links[0]
    text = value.strip()
    return text or None
