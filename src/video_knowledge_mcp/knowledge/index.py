"""In-memory index of the vault, rebuilt incrementally from Markdown (mtime based).

Markdown is the only source of truth: titles, aliases, tags, typed relations and
source ids are all read from notes, so the index can always be rebuilt.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any, Literal

from ..vault import frontmatter
from ..vault.filesystem import FilesystemVault
from ..vault.markdown import extract_wikilinks, headings, wikilink
from .relations import RELATION_TYPES

logger = logging.getLogger(__name__)

_MAX_BODY_CHARS = 200_000
_WORD = re.compile(r"\w+", re.UNICODE)
_FENCE = re.compile(r"^\s*(```|~~~)")
_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
# "- [[Target|alias]] — `extends`: justification" (lines the server writes)
_RELATION_LINE = re.compile(
    r"^\s*[-*]\s+\[\[([^\[\]|#]+)(?:#[^\[\]|]*)?(?:\|[^\[\]]*)?\]\]\s*[—–-]\s*`([a-z_]+)`:?\s*(.*)$"
)
_STOPWORDS_TEXT = """
    a al algo algun alguna algunos ante antes aqui asi aun como con contra cual cuando de del
    desde donde dos el ella ellas ellos en entre era eran es esa ese eso esta estan este esto
    fue fueron ha han hasta hay la las le les lo los mas me mi mis muy ni no nos o otra otro
    para pero poco por porque que quien se ser si sin sobre son su sus tambien te tiene tienen
    todo todos tu un una uno unos y ya
    an and are as at be been but by can do does for from had has have he her his how i if in
    into is it its just more most my not of on or our out over she so some such than that the
    their them then there these they this those to too up us very was we were what when where
    which who why will with would you your
"""
STOPWORDS = frozenset(_STOPWORDS_TEXT.split())

Direction = Literal["outgoing", "incoming"]


def fold(text: str) -> str:
    """Case- and accent-insensitive comparison key."""
    decomposed = unicodedata.normalize("NFKD", text or "")
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return " ".join(stripped.casefold().split())


def tokenize(text: str) -> list[str]:
    """Folded word tokens without stopwords, with a light plural normalization."""
    tokens = []
    for word in _WORD.findall(fold(text)):
        if word in STOPWORDS or (len(word) < 2 and not word.isdigit()):
            continue
        if len(word) > 4 and word.endswith("ies"):
            word = word[:-3] + "y"
        elif len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        tokens.append(word)
    return tokens


@dataclass(frozen=True)
class DeclaredRelation:
    """A typed relation written in a note (frontmatter or a relation line)."""

    direction: Direction  # from the point of view of the note that declares it
    type: str
    target: str  # link target as written
    justification: str
    origin: Literal["frontmatter", "relations_section", "backlink_section"]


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
    mtime_ns: int = 0
    size: int = 0
    relations: dict[str, list[str]] = field(default_factory=dict)
    declared: list[DeclaredRelation] = field(default_factory=list)
    terms: Counter[str] = field(default_factory=Counter)
    length: int = 0

    @property
    def folder(self) -> str:
        return str(PurePosixPath(self.path).parent)

    @property
    def names(self) -> list[str]:
        """All names a note is known by (stem, title, aliases)."""
        seen: dict[str, str] = {}
        for name in (self.stem, self.title, *self.aliases):
            if name and fold(name) not in seen:
                seen[fold(name)] = name
        return list(seen.values())

    def list_property(self, key: str) -> list[str]:
        return frontmatter.as_list(self.properties.get(key))


class VaultIndex:
    def __init__(
        self, vault: FilesystemVault, managed_heading: str = "Vídeos y documentos relacionados"
    ) -> None:
        self.vault = vault
        self.managed_heading = managed_heading
        self._records: dict[str, NoteRecord] = {}

    # --------------------------------------------------------------- refresh
    def refresh(self) -> None:
        seen: set[str] = set()
        for rel in self.vault.iter_note_paths():
            seen.add(rel)
            try:
                st = (self.vault.root / rel).stat()
            except OSError:
                continue
            current = self._records.get(rel)
            if (
                current is not None
                and current.mtime_ns == st.st_mtime_ns
                and current.size == st.st_size
            ):
                continue
            try:
                record = self._load(rel)
                record.mtime_ns = st.st_mtime_ns
                record.size = st.st_size
                self._records[rel] = record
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
        aliases = frontmatter.as_list(props.get("aliases"))
        relations = {
            rel_type: [
                t for t in (_link_target(v) for v in frontmatter.as_list(props.get(rel_type))) if t
            ]
            for rel_type in RELATION_TYPES
            if props.get(rel_type)
        }
        body = note.body[:_MAX_BODY_CHARS]
        heading_texts = [text for _, text in headings(body)]
        declared = [
            DeclaredRelation("outgoing", rel_type, target, "", "frontmatter")
            for rel_type, targets in relations.items()
            for target in targets
        ]
        declared += self._section_relations(body)
        terms: Counter[str] = Counter()
        weighted = [
            (title, 3),
            (" ".join(aliases), 3),
            (" ".join(tags).replace("/", " "), 2),
            (" ".join(heading_texts), 2),
            (" ".join(frontmatter.as_list(props.get("concepts"))), 2),
            (" ".join(frontmatter.as_list(props.get("topics"))), 2),
            (str(props.get("summary") or ""), 1),
            (body, 1),
        ]
        for text, weight in weighted:
            for token in tokenize(text):
                terms[token] += weight
        return NoteRecord(
            path=note.path,
            stem=stem,
            title=title,
            aliases=aliases,
            tags=tags,
            note_type=str(props["type"]) if props.get("type") else None,
            properties=props,
            headings=heading_texts,
            body=body,
            links=extract_wikilinks(note.text),
            mtime=note.mtime,
            relations=relations,
            declared=declared,
            terms=terms,
            length=sum(terms.values()),
        )

    def _section_relations(self, body: str) -> list[DeclaredRelation]:
        found: list[DeclaredRelation] = []
        current = ""
        in_fence = False
        managed = fold(self.managed_heading)
        for line in body.splitlines():
            if _FENCE.match(line):
                in_fence = not in_fence
                continue
            if in_fence:
                continue
            heading = _HEADING.match(line)
            if heading:
                current = fold(heading.group(2))
                continue
            match = _RELATION_LINE.match(line)
            if not match or match.group(2) not in RELATION_TYPES:
                continue
            if current == managed:
                direction: Direction = "incoming"
                origin: Literal["relations_section", "backlink_section"] = "backlink_section"
            else:
                direction, origin = "outgoing", "relations_section"
            found.append(
                DeclaredRelation(
                    direction, match.group(2), match.group(1).strip(), match.group(3), origin
                )
            )
        return found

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
            exact = [r for r in self._records.values() if fold(r.path.removesuffix(".md")) == key]
            if exact:
                return exact
            by_path = [r for r in self._records.values() if _path_matches(r.path, key)]
            if by_path:
                return by_path
        for attribute in ("stem", "title"):
            matches = [r for r in self._records.values() if fold(getattr(r, attribute)) == key]
            if matches:
                return matches
        return [r for r in self._records.values() if any(fold(a) == key for a in r.aliases)]

    def resolve_link(self, target: str) -> NoteRecord | None:
        """How Obsidian resolves a wikilink: by path or file name only (never by alias)."""
        key = fold(target.removesuffix(".md"))
        if "/" in target:
            exact = [r for r in self._records.values() if fold(r.path.removesuffix(".md")) == key]
            if len(exact) == 1:
                return exact[0]
            matches = [r for r in self._records.values() if _path_matches(r.path, key)]
        else:
            matches = [r for r in self._records.values() if fold(r.stem) == key]
        return matches[0] if len(matches) == 1 else None

    def stem_is_unique(self, stem: str) -> bool:
        key = fold(stem)
        return sum(1 for r in self._records.values() if fold(r.stem) == key) <= 1

    def link_for(self, path: str, display: str | None = None) -> str:
        """Unambiguous wikilink to ``path``: the stem when unique, else the full path."""
        return wikilink(self.link_target(path), display)

    def link_target(self, path: str) -> str:
        record = self.get(path)
        stem = record.stem if record else PurePosixPath(path).stem
        return stem if self.stem_is_unique(stem) else path.removesuffix(".md")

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
        return [
            r
            for r in self._records.values()
            if r.path != record.path and any(self._link_points_to(link, record) for link in r.links)
        ]

    def _link_points_to(self, link: str, record: NoteRecord) -> bool:
        key = fold(link.removesuffix(".md"))
        if "/" in link:
            exact = [r for r in self._records.values() if fold(r.path.removesuffix(".md")) == key]
            if exact:
                return record in exact
            return _path_matches(record.path, key)
        return fold(record.stem) == key

    def tag_counts(self) -> Counter[str]:
        return Counter(tag for r in self._records.values() for tag in r.tags)

    def folders_under(self, root: str) -> list[str]:
        """Existing note folders below ``root`` (vault-relative), e.g. knowledge topics."""
        prefix = root.rstrip("/") + "/"
        folders = {
            r.folder[len(prefix) :] for r in self._records.values() if r.folder.startswith(prefix)
        }
        directory = self.vault.root / root
        if directory.is_dir():
            folders |= {
                p.name for p in directory.iterdir() if p.is_dir() and not p.name.startswith(".")
            }
        return sorted(folders)


def _path_matches(path: str, key: str) -> bool:
    folded = fold(path.removesuffix(".md"))
    return folded == key or folded.endswith("/" + key)


def _link_target(value: str) -> str | None:
    links = extract_wikilinks(value)
    if links:
        return links[0]
    text = value.strip()
    return text or None
