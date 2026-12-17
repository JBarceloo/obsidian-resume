"""Read side of the vault: the notes of a topic, and synthesis notes.

A synthesis note combines several existing notes (articles, concepts, other
syntheses) into one text written by the agent. Its sources are always existing
notes, never transcripts or page sources, and are recorded as links.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from pathlib import PurePosixPath
from typing import Any, Literal

from ..errors import ErrorCode, Stage, VideoKnowledgeError, input_error
from ..models import SOURCE_NOTE_TYPES
from ..settings import Settings
from ..vault import frontmatter
from ..vault.filesystem import FilesystemVault
from ..vault.markdown import extract_wikilinks, remove_section, wikilink
from ..vault.paths import safe_filename
from .index import NoteRecord, VaultIndex, fold
from .search import SearchEngine
from .topics import TOPIC_TYPE, TopicService

SYNTHESIS_TYPE = "synthesis"
MIN_CONTENT_CHARS = 300
MIN_SOURCES = 2
_SUMMARY_CHARS = 300


@dataclass
class TopicNote:
    path: str
    title: str
    type: str | None
    summary: str | None
    date: str | None


@dataclass
class SynthesisDraft:
    title: str
    content: str
    source_paths: list[str]
    topics: list[str]
    draft_model: str
    question: str | None = None


@dataclass
class SynthesisOutcome:
    status: Literal["created", "updated"]
    path: str
    link: str
    sources: list[str] = field(default_factory=list)
    topics: list[str] = field(default_factory=list)
    created_topics: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


class SynthesisService:
    def __init__(
        self,
        settings: Settings,
        vault: FilesystemVault,
        index: VaultIndex,
        search: SearchEngine,
        topics: TopicService,
    ) -> None:
        self._settings = settings
        self._vault = vault
        self._index = index
        self._search = search
        self._topics = topics

    # ---------------------------------------------------------------- topics
    def topic_notes(self, topic: str) -> tuple[str, list[TopicNote]]:
        """The hub path of ``topic`` and the notes whose ``topics`` link it."""
        self._index.refresh()
        hubs = [r for r in self._index.resolve(topic) if r.note_type == TOPIC_TYPE]
        if len(hubs) != 1:
            existing = ", ".join(self._search.existing_topics()) or "none yet"
            problem = "matches several topic hubs" if hubs else "is not a topic in the vault"
            raise VideoKnowledgeError(
                ErrorCode.NOTE_NOT_FOUND,
                f"'{topic}' {problem}.",
                recovery=f"Use one of the existing topics: {existing}.",
                stage=Stage.INPUT,
            )
        hub = hubs[0]
        notes = [
            _topic_note(record)
            for record in self._index.records()
            if record.path != hub.path and self._links_hub(record, hub)
        ]
        notes.sort(key=lambda n: (n.type or "", n.date or "", n.title))
        return hub.path, notes

    def _links_hub(self, record: NoteRecord, hub: NoteRecord) -> bool:
        for value in record.list_property("topics"):
            target = self._index.resolve_link(_link_target(value))
            if target is not None and target.path == hub.path:
                return True
        return False

    # ------------------------------------------------------------- synthesis
    async def save(self, draft: SynthesisDraft, *, update_existing: bool) -> SynthesisOutcome:
        title = " ".join(draft.title.split())
        if not title:
            raise input_error("The synthesis needs a title.")
        body = _clean_content(draft.content)
        sources = self._sources(draft.source_paths)
        path = f"{self._settings.vault.syntheses_dir.rstrip('/')}/{safe_filename(title)}.md"

        existing = None
        if self._vault.exists(path):
            existing = self._vault.read_note(path)
            if existing.properties.get("type") != SYNTHESIS_TYPE:
                raise VideoKnowledgeError(
                    ErrorCode.DUPLICATE_DETECTED,
                    f"{path} already exists and is not a synthesis note.",
                    recovery="Choose another title; that note is never replaced.",
                    stage=Stage.KNOWLEDGE,
                    details={"paths": [path]},
                )
            if not update_existing:
                raise VideoKnowledgeError(
                    ErrorCode.DUPLICATE_DETECTED,
                    f"A synthesis named '{title}' already exists: {path}.",
                    recovery="Read it with get_note. Replace it only if the user asks "
                    "(update_existing=true), or choose another title.",
                    stage=Stage.KNOWLEDGE,
                    details={"paths": [path]},
                )

        resolution = await self._topics.resolve(draft.topics, create=True)
        topic_values = _disambiguate_topic_links(resolution.values, resolution.created, path)
        today = date.today()
        created_at = existing.properties.get("created_at", today) if existing else today
        content = self._render(title, body, draft, sources, topic_values, created_at, today)
        if existing is None:
            written = await self._vault.create_note(path, content)
            status: Literal["created", "updated"] = "created"
        else:
            written = await self._vault.replace_note(path, content, expected_sha256=existing.sha256)
            status = "updated"
        self._index.refresh()
        return SynthesisOutcome(
            status=status,
            path=written,
            link=self._index.link_for(written),
            sources=sources,
            topics=topic_values,
            created_topics=resolution.created,
            warnings=resolution.warnings + self._link_warnings(body, sources),
        )

    def _link_warnings(self, body: str, sources: list[str]) -> list[str]:
        """Wikilinks in the text that are not sources: not checked, or missing."""
        warnings: list[str] = []
        for target in dict.fromkeys(extract_wikilinks(body)):
            record = self._index.resolve_link(target)
            if record is None:
                warnings.append(f"[[{target}]] is linked in the text but does not exist.")
            elif record.path not in sources and record.note_type != TOPIC_TYPE:
                warnings.append(
                    f"[[{target}]] is linked in the text but is not a source; read it and add "
                    "it to source_paths, or remove the link."
                )
        return warnings

    def _sources(self, targets: list[str]) -> list[str]:
        self._index.refresh()
        paths: list[str] = []
        problems: list[str] = []
        for target in targets:
            matches = self._index.resolve(target)
            if len(matches) != 1:
                problems.append(
                    f"source '{target}' " + ("is ambiguous" if matches else "does not exist")
                )
            elif matches[0].note_type in SOURCE_NOTE_TYPES:
                problems.append(
                    f"source '{target}' is a transcript or page source; cite the article instead"
                )
            else:
                paths.append(matches[0].path)
        if problems:
            raise input_error("; ".join(problems), recovery="Use exact vault-relative paths.")
        paths = list(dict.fromkeys(paths))
        if len(paths) < MIN_SOURCES:
            raise input_error(
                f"A synthesis needs at least {MIN_SOURCES} different source notes.",
                recovery="Combine several notes; for one note, answer the user directly.",
            )
        return paths

    def _render(
        self,
        title: str,
        body: str,
        draft: SynthesisDraft,
        sources: list[str],
        topics: list[str],
        created_at: Any,
        updated_at: date,
    ) -> str:
        links = [self._index.link_for(p) for p in sources]
        properties: dict[str, Any] = {
            "type": SYNTHESIS_TYPE,
            "title": title,
            "question": " ".join(draft.question.split()) if draft.question else None,
            "topics": topics or None,
            "sources": links,
            "source_count": len(links),
            "draft_model": draft.draft_model,
            "tags": ["knowledge/synthesis"],
            "created_at": created_at,
            "updated_at": updated_at,
        }
        return (
            frontmatter.dump(properties)
            + f"\n# {title}\n\n"
            + body
            + "\n\n## Fuentes\n\n"
            + "".join(f"- {link}\n" for link in links)
        )


def _clean_content(content: str) -> str:
    text = content.replace("\r\n", "\n").strip()
    if text.startswith("---"):
        raise input_error("content must not include frontmatter.")
    lines = text.splitlines()
    if lines and lines[0].startswith("# "):
        text = "\n".join(lines[1:]).strip()
    text = remove_section(text, "Fuentes").strip()
    if len(text) < MIN_CONTENT_CHARS:
        raise input_error(
            f"The synthesis has {len(text)} characters; at least {MIN_CONTENT_CHARS} are needed.",
            recovery="Write the synthesis from the source notes: agreements, disagreements and "
            "open questions.",
        )
    return text


def _topic_note(record: NoteRecord) -> TopicNote:
    summary = record.properties.get("summary")
    when = next(
        (
            record.properties.get(key)
            for key in ("published_at", "updated_at", "created_at", "processed_at")
            if record.properties.get(key)
        ),
        None,
    )
    return TopicNote(
        path=record.path,
        title=record.title,
        type=record.note_type,
        summary=" ".join(str(summary).split()) if summary else _first_paragraph(record.body),
        date=str(when) if when else None,
    )


def _first_paragraph(body: str) -> str | None:
    """The first prose paragraph (no heading, list, quote, callout, table or code)."""
    for paragraph in body.replace("\r\n", "\n").split("\n\n"):
        text = paragraph.strip()
        if not text or text[0] in "#>-*|`<" or text[:2].rstrip(".").isdigit():
            continue
        flat = " ".join(text.split())
        if len(flat) > _SUMMARY_CHARS:
            flat = flat[: _SUMMARY_CHARS - 1].rsplit(" ", 1)[0] + "…"
        return flat
    return None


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


def _link_target(value: str) -> str:
    return value.strip().removeprefix("[[").removesuffix("]]").split("|")[0].split("#")[0]
