"""Canonical concept notes (SPEC §8.4, §8.5).

A note is created only when no equivalent exists and the agent is confident the
concept is reusable; exact duplicates are refused, doubtful cases become a
proposal. Sources are always recorded (provenance) and never invented: every
source must be an existing note.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from pathlib import PurePosixPath
from typing import Any, Literal

from ..errors import ErrorCode, Stage, VideoKnowledgeError, input_error
from ..settings import Settings
from ..vault import frontmatter
from ..vault.filesystem import FilesystemVault
from ..vault.markdown import extract_wikilinks, headings, remove_section, wikilink
from ..vault.paths import safe_filename
from .graph import GraphService, Proposal
from .index import VaultIndex, fold
from .search import DuplicateCandidate, SearchEngine
from .topics import TopicService

MIN_CONTENT_CHARS = 150


@dataclass
class ConceptDraft:
    title: str
    content: str
    aliases: list[str] = field(default_factory=list)
    source_paths: list[str] = field(default_factory=list)
    related: list[str] = field(default_factory=list)
    folder: str | None = None
    tags: list[str] = field(default_factory=list)
    confidence: float = 1.0


@dataclass
class ConceptOutcome:
    status: Literal["created", "proposed"]
    path: str
    link: str
    duplicates: list[DuplicateCandidate] = field(default_factory=list)
    proposal: Proposal | None = None
    reason: str | None = None
    created_topics: list[str] = field(default_factory=list)


class ConceptService:
    def __init__(
        self,
        settings: Settings,
        vault: FilesystemVault,
        index: VaultIndex,
        search: SearchEngine,
        graph: GraphService,
        topics: TopicService,
    ) -> None:
        self._settings = settings
        self._vault = vault
        self._index = index
        self._search = search
        self._graph = graph
        self._topics = topics

    async def create(self, draft: ConceptDraft) -> ConceptOutcome:
        title = " ".join(draft.title.split())
        body = self._clean_content(draft.content, title)
        sources = self._resolve_all(draft.source_paths, "source")
        if not sources:
            raise input_error(
                "A concept note needs at least one existing source note (provenance).",
                recovery="Pass the saved article path in source_paths.",
            )
        related = self._resolve_all(draft.related, "related note")
        path = self._path(title, draft.folder)

        duplicates = self._search.duplicates(
            title=title,
            aliases=draft.aliases,
            concepts=[],
            threshold=self._settings.knowledge.duplicate_similarity_threshold,
        )
        exact = [d for d in duplicates if d.kind == "exact_name"]
        if exact or self._vault.exists(path):
            paths = [d.record.path for d in exact] or [path]
            raise VideoKnowledgeError(
                ErrorCode.DUPLICATE_DETECTED,
                f"A note named '{title}' already exists: {', '.join(paths)}.",
                recovery="Reuse the existing note: link to it and relate it instead of creating "
                "a new one. Notes are never merged automatically.",
                stage=Stage.KNOWLEDGE,
                details={"paths": paths},
            )

        reason = None
        if not self._settings.vault.create_concept_notes:
            reason = "automatic concept-note creation is disabled ([vault].create_concept_notes)"
        elif duplicates:
            reason = "similar notes exist: " + ", ".join(
                f"{d.record.path} ({d.kind} {d.similarity:.2f})" for d in duplicates[:5]
            )
        elif draft.confidence < self._settings.knowledge.create_concept_note_threshold:
            reason = (
                f"confidence {draft.confidence:.2f} is below the concept-note threshold "
                f"{self._settings.knowledge.create_concept_note_threshold:.2f}"
            )
        topic = self._topics.folder_topic(path)
        topics = await self._topics.resolve([topic] if topic else [], create=reason is None)
        topic_values = _disambiguate_topic_links(topics.values, topics.created, path)
        content = self.render(title, body, draft, sources, related, topic_values)
        if reason:
            proposal = self._graph.propose_note(path, content, reason=reason, title=title)
            return ConceptOutcome(
                status="proposed",
                path=path,
                link=_link(path),
                duplicates=duplicates,
                proposal=proposal,
                reason=reason,
            )
        created = await self._vault.create_note(path, content)
        self._index.refresh()
        return ConceptOutcome(
            status="created",
            path=created,
            link=self._index.link_for(created),
            created_topics=topics.created,
        )

    # -------------------------------------------------------------- helpers
    def _clean_content(self, content: str, title: str) -> str:
        text = content.replace("\r\n", "\n").strip()
        if text.startswith("---"):
            raise input_error("content must not include frontmatter.")
        lines = text.splitlines()
        if lines and lines[0].startswith("# "):
            text = "\n".join(lines[1:]).strip()
        text = remove_section(text, "Fuentes").strip()
        if len(text) < MIN_CONTENT_CHARS:
            raise input_error(
                f"The concept content has {len(text)} characters; at least "
                f"{MIN_CONTENT_CHARS} are needed to define '{title}' without a stub.",
                recovery="Define the concept from the sources (Definición, Cómo funciona…), "
                "or do not create a note for it.",
            )
        return text

    def _resolve_all(self, targets: list[str], label: str) -> list[str]:
        self._index.refresh()
        paths: list[str] = []
        problems: list[str] = []
        for target in targets:
            matches = self._index.resolve(target)
            if len(matches) == 1:
                paths.append(matches[0].path)
            else:
                problems.append(
                    f"{label} '{target}' " + ("is ambiguous" if matches else "does not exist")
                )
        if problems:
            raise input_error("; ".join(problems), recovery="Use exact vault-relative paths.")
        return list(dict.fromkeys(paths))

    def _path(self, title: str, folder: str | None) -> str:
        cfg = self._settings.vault
        segments = [
            safe_filename(part, max_length=80)
            for part in (folder or cfg.default_concept_folder).replace("\\", "/").split("/")
            if part.strip() and part.strip() not in (".", "..")
        ] or [cfg.default_concept_folder]
        return "/".join([cfg.knowledge_dir, *segments, f"{safe_filename(title)}.md"])

    def render(
        self,
        title: str,
        body: str,
        draft: ConceptDraft,
        sources: list[str],
        related: list[str],
        topics: list[str] | None = None,
    ) -> str:
        today = date.today()
        source_links = [self._index.link_for(p) for p in sources]
        related_links = [self._index.link_for(p) for p in related]
        properties: dict[str, Any] = {
            "type": "concept",
            "title": title,
            "aliases": [a for a in dict.fromkeys(draft.aliases) if fold(a) != fold(title)],
            "tags": list(
                dict.fromkeys(["knowledge/concept", *(t.lstrip("#") for t in draft.tags)])
            ),
            "topics": topics or None,
            "related_notes": related_links,
            "sources": source_links,
            "created_at": today,
            "updated_at": today,
        }
        parts = [frontmatter.dump(properties), f"\n# {title}\n\n", body.strip(), "\n"]
        existing_headings = {fold(text) for _, text in headings(body)}
        if related_links and fold("Relaciones") not in existing_headings:
            parts.append("\n## Relaciones\n\n" + "".join(f"- {r}\n" for r in related_links))
        parts.append("\n## Fuentes\n\n" + "".join(f"- {s}\n" for s in source_links))
        return "".join(parts)


def _disambiguate_topic_links(
    values: list[str], created_hubs: list[str], note_path: str
) -> list[str]:
    """Use full-path wikilinks when a newly created topic hub shares the note's stem."""
    note_stem = fold(PurePosixPath(note_path).stem)
    hub_by_stem = {fold(PurePosixPath(p).stem): p for p in created_hubs}
    if note_stem not in hub_by_stem:
        return values
    hub_link = wikilink(hub_by_stem[note_stem])
    out: list[str] = []
    for value in values:
        targets = extract_wikilinks(value)
        if targets and "/" not in targets[0] and fold(targets[0]) == note_stem:
            out.append(hub_link)
        else:
            out.append(value)
    return out


def _link(path: str) -> str:
    return "[[" + path.rsplit("/", 1)[-1].removesuffix(".md") + "]]"
