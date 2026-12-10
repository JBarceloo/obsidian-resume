"""Topic hubs: the sections (AI, Software Engineering…) that group the graph.

A hub is a note ``<topics_dir>/<Topic>.md`` with ``type: topic``, kept apart from the
concept notes. A concept in ``<knowledge_dir>/<Topic>/`` links the hub named after its folder.
Articles and concepts link it from their ``topics`` property, which gives Obsidian's
graph one edge per membership. The hub lists its members with inline Bases
(``file.hasLink(this.file)``), so the server never edits a hub after creating it.

Topic names are reused, never duplicated: an existing hub (by name, title or
alias) is linked; a similar hub or a non-topic note with the same name blocks the
creation and the name stays plain text with a warning.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date
from pathlib import PurePosixPath

from ..errors import ErrorCode, VideoKnowledgeError
from ..settings import Settings
from ..vault import frontmatter
from ..vault.dashboard import NEW_TYPE_FILTER
from ..vault.filesystem import FilesystemVault
from ..vault.paths import safe_filename
from .index import VaultIndex, fold
from .search import SearchEngine

logger = logging.getLogger(__name__)

TOPIC_TYPE = "topic"

_HUB_HEAD = """\
# {title}

Sección temática. Las listas se actualizan solas con las notas que enlazan este tema \
desde su propiedad `topics`.

## Artículos

```base
filters:
  and:
@@ARTICLE_TYPE_FILTER@@    - 'file.hasLink(this.file)'
views:
  - type: table
    name: Artículos
    order:
      - file.name
      - creator
      - article_type
      - published_at
    sort:
      - property: published_at
        direction: DESC
```

""".replace("@@ARTICLE_TYPE_FILTER@@", NEW_TYPE_FILTER)

# Hubs created before syntheses existed end with this section; ``upgrade-bases``
# appends SYNTHESES_SECTION after it.
CONCEPTS_SECTION = """\
## Conceptos

```base
filters:
  and:
    - 'type == "concept"'
    - 'file.hasLink(this.file)'
views:
  - type: table
    name: Conceptos
    order:
      - file.name
      - sources
```
"""

SYNTHESES_HEADING = "## Síntesis"
SYNTHESES_SECTION = """\
## Síntesis

```base
filters:
  and:
    - 'type == "synthesis"'
    - 'file.hasLink(this.file)'
views:
  - type: table
    name: Síntesis
    order:
      - file.name
      - source_count
      - updated_at
    sort:
      - property: updated_at
        direction: DESC
```
"""

_HUB_BODY = _HUB_HEAD + CONCEPTS_SECTION + "\n" + SYNTHESES_SECTION


@dataclass
class TopicResolution:
    values: list[str] = field(default_factory=list)  # wikilinks, or plain names when blocked
    created: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


class TopicService:
    def __init__(
        self,
        settings: Settings,
        vault: FilesystemVault,
        index: VaultIndex,
        search: SearchEngine,
    ) -> None:
        self._settings = settings
        self._vault = vault
        self._index = index
        self._search = search

    async def resolve(self, names: list[str], *, create: bool = True) -> TopicResolution:
        """Map topic names to hub links, creating missing hubs when ``create`` is true."""
        result = TopicResolution()
        seen: set[str] = set()
        for raw in names:
            name = " ".join(raw.replace("[[", "").replace("]]", "").split("|")[0].split())
            if not name or fold(name) in seen:
                continue
            seen.add(fold(name))
            value, created, warning = await self._resolve_one(name, create)
            result.values.append(value)
            result.created += created
            if warning:
                result.warnings.append(warning)
        return result

    def folder_topic(self, path: str) -> str | None:
        """Topic of a note stored in a knowledge subfolder (None for the default folder)."""
        root = self._settings.vault.knowledge_dir.rstrip("/") + "/"
        if not path.startswith(root):
            return None
        parts = PurePosixPath(path[len(root) :]).parts
        if len(parts) < 2 or fold(parts[0]) == fold(self._settings.vault.default_concept_folder):
            return None
        return parts[0]

    async def _resolve_one(self, name: str, create: bool) -> tuple[str, list[str], str | None]:
        self._index.refresh()
        # The hub file is named after the sanitized name: check both, or "Foo: Bar"
        # could create a second "Foo Bar" note and make [[Foo Bar]] ambiguous.
        matches = self._index.resolve(name) or self._index.resolve(safe_filename(name))
        hubs = [r for r in matches if r.note_type == TOPIC_TYPE]
        if len(hubs) == 1:
            return self._index.link_for(hubs[0].path), [], None
        if hubs:
            paths = ", ".join(r.path for r in hubs)
            return name, [], f"Topic '{name}' matches several hubs ({paths}); left as text."
        if matches:
            return (
                name,
                [],
                f"Topic '{name}' was left as text: {matches[0].path} has that name and is not "
                "a topic hub.",
            )
        similar = [
            d.record.title
            for d in self._search.duplicates(
                title=name,
                aliases=[],
                concepts=[],
                threshold=self._settings.knowledge.duplicate_similarity_threshold,
            )
            if d.record.note_type == TOPIC_TYPE
        ]
        if similar:
            return (
                name,
                [],
                f"Topic '{name}' was left as text: it looks like the existing topic "
                f"'{similar[0]}'. Reuse that name.",
            )
        if not create:
            return name, [], None
        path = self._hub_path(name)
        try:
            created = await self._vault.create_note(path, self.render_hub(name))
        except VideoKnowledgeError as exc:
            if exc.code != ErrorCode.NOTE_EXISTS:
                raise
            logger.info("topic hub %s appeared concurrently; reusing it", path)
            self._index.refresh()
            record = self._index.get(path)
            if record is None or record.note_type != TOPIC_TYPE:
                return name, [], f"Topic '{name}' was left as text: {path} is not a topic hub."
            return self._index.link_for(path), [], None
        self._index.refresh()
        return self._index.link_for(created), [created], None

    def _hub_path(self, name: str) -> str:
        return f"{self._settings.vault.topics_dir.rstrip('/')}/{safe_filename(name)}.md"

    @staticmethod
    def render_hub(name: str) -> str:
        properties = {
            "type": TOPIC_TYPE,
            "title": name,
            "aliases": [],
            "tags": ["knowledge/topic"],
            "created_at": date.today(),
        }
        return frontmatter.dump(properties) + "\n" + _HUB_BODY.format(title=name)
