"""Graph changes: validated relations, backlinks, proposals and related documents.

Every edit of an existing note is an append to a server-managed section
(``insert_in_section``), guarded by the note's hash, idempotent and recorded.
Edits the server is not confident about become proposals stored in SQLite and
are applied only through ``apply_graph_changes``.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from typing import Literal

from pydantic import BaseModel, Field

from ..errors import ErrorCode, Stage, VideoKnowledgeError
from ..jobs.repository import Repository
from ..models import ARTICLE_NOTE_TYPES, SOURCE_NOTE_TYPES
from ..settings import Settings
from ..vault import frontmatter
from ..vault.filesystem import FilesystemVault, sha256_text
from ..vault.markdown import insert_in_section, wikilink
from .index import NoteRecord, VaultIndex, fold
from .relations import (
    RejectedRelation,
    RelationInput,
    ResolvedRelation,
    render_backlink_line,
    render_relation_line,
)

logger = logging.getLogger(__name__)

RELATIONS_HEADING = "Relaciones con mi conocimiento"
# Weak or sensitive relation types never create a backlink without review.
_REVIEW_ONLY_BACKLINKS = {"contradicts", "related_to"}

ChangeKind = Literal["backlink", "relation", "create_note"]
ChangeStatus = Literal["pending", "applied", "already_present", "rejected", "failed"]
NoteChanged = Callable[[str, str, str], None]


class GraphChange(BaseModel):
    change_id: str
    kind: ChangeKind
    note_path: str = Field(description="Note that is modified or created.")
    heading: str | None = None
    line: str | None = None
    dedupe_target: str | None = None
    content: str | None = Field(default=None, description="Full note content (create_note).")
    relation_type: str | None = None
    other_path: str | None = None
    confidence: float | None = None
    justification: str | None = None
    reason: str = ""
    status: ChangeStatus = "pending"
    detail: str | None = None


class Proposal(BaseModel):
    proposal_id: str
    source_path: str
    status: str
    changes: list[GraphChange]
    created_at: str | None = None
    updated_at: str | None = None


class RelatedDocument(BaseModel):
    direction: Literal["outgoing", "incoming", "links_to", "linked_from"]
    relation_type: str | None = None
    path: str | None = None
    target: str = Field(description="Link target as written in the note.")
    justification: str | None = None
    origin: str


class GraphService:
    def __init__(
        self,
        settings: Settings,
        vault: FilesystemVault,
        index: VaultIndex,
        repository: Repository,
    ) -> None:
        self._settings = settings
        self._vault = vault
        self._index = index
        self._repo = repository
        self._listeners: list[NoteChanged] = []

    def on_note_changed(self, listener: NoteChanged) -> None:
        """Register ``listener(path, old_sha256, new_sha256)`` for server-made edits."""
        self._listeners.append(listener)

    # ------------------------------------------------------------ relations
    def resolve_relations(
        self, relations: list[RelationInput], *, source_path: str | None = None
    ) -> tuple[list[ResolvedRelation], list[RejectedRelation]]:
        """Validate agent relations against the vault; never guess a target."""
        self._index.refresh()
        accepted: list[ResolvedRelation] = []
        rejected: list[RejectedRelation] = []
        seen: set[tuple[str, str]] = set()
        for relation in relations:
            problems = relation.problems()
            matches = self._index.resolve(relation.target)
            if not matches:
                problems.append("target note not found in the vault (use search_vault)")
            elif len(matches) > 1:
                problems.append(
                    "ambiguous target, matches: " + ", ".join(m.path for m in matches[:5])
                )
            elif matches[0].note_type in SOURCE_NOTE_TYPES:
                problems.append("relations must point to notes, not transcripts or page sources")
            elif source_path and matches[0].path == source_path:
                problems.append("a note cannot be related to itself")
            if problems:
                rejected.append(
                    RejectedRelation(
                        target=relation.target, type=relation.type, reason="; ".join(problems)
                    )
                )
                continue
            target = matches[0]
            if (target.path, relation.type) in seen:
                continue
            seen.add((target.path, relation.type))
            display = target.title if fold(target.title) != fold(target.stem) else None
            accepted.append(
                ResolvedRelation(
                    target_path=target.path,
                    target_link=self._index.link_for(target.path, display),
                    **relation.model_dump(exclude={"target"}),
                )
            )
        return accepted, rejected

    def backlink_policy(self, relation: ResolvedRelation) -> str | None:
        """``None`` if a backlink may be applied automatically, else the review reason."""
        cfg = self._settings.knowledge
        if cfg.require_approval_for_existing_note_edits:
            return "edits of existing notes require approval (configuration)"
        if relation.type in _REVIEW_ONLY_BACKLINKS:
            return f"'{relation.type}' backlinks always need review"
        if relation.confidence < cfg.backlink_min_confidence:
            return (
                f"confidence {relation.confidence:.2f} is below the backlink threshold "
                f"{cfg.backlink_min_confidence:.2f}"
            )
        return None

    # ------------------------------------------------------- article linking
    async def link_article(
        self,
        article_path: str,
        linked: list[ResolvedRelation],
        weak: list[ResolvedRelation],
        *,
        backlinks: bool,
        proposal_id: str | None = None,
    ) -> tuple[list[GraphChange], Proposal | None]:
        """Apply confident backlinks for a saved article; propose everything else.

        ``linked`` relations are already in the article; ``weak`` ones (below the
        link threshold) are proposed both as article relation lines and backlinks.
        """
        self._index.refresh()
        article_link = self._index.link_for(article_path)
        article_target = self._index.link_target(article_path)
        auto: list[GraphChange] = []
        review: list[GraphChange] = []
        counter = iter(range(1, 10_000))
        for relation in linked:
            if not backlinks:
                continue
            change = self._backlink_change(
                next(counter), article_path, article_link, article_target, relation
            )
            reason = self.backlink_policy(relation)
            if reason is None:
                auto.append(change)
            else:
                change.reason = reason
                review.append(change)
        for relation in weak:
            reason = (
                f"confidence {relation.confidence:.2f} is below the link threshold "
                f"{self._settings.knowledge.link_threshold:.2f}"
            )
            review.append(
                self._relation_change(next(counter), article_path, relation, reason=reason)
            )
            if backlinks:
                change = self._backlink_change(
                    next(counter), article_path, article_link, article_target, relation
                )
                change.reason = reason
                review.append(change)
        for change in auto:
            await self._apply_change(change)
        # A failed automatic edit is not lost: it becomes a proposal for review.
        for change in auto:
            if change.status == "failed":
                review.append(
                    change.model_copy(
                        update={
                            "status": "pending",
                            "reason": f"automatic edit failed: {change.detail}",
                            "detail": None,
                        }
                    )
                )
        proposal = None
        if review:
            proposal = Proposal(
                proposal_id=proposal_id or new_proposal_id(),
                source_path=article_path,
                status="pending",
                changes=review,
            )
            self._save(proposal)
            await self._set_review_status(article_path, "pending")
        return [c for c in auto if c.status != "failed"], proposal

    def _backlink_change(
        self,
        number: int,
        source_path: str,
        source_link: str,
        source_target: str,
        relation: ResolvedRelation,
    ) -> GraphChange:
        return GraphChange(
            change_id=f"c{number}",
            kind="backlink",
            note_path=relation.target_path,
            heading=self._settings.knowledge.managed_section_heading,
            line=render_backlink_line(source_link, relation),
            dedupe_target=source_target,
            relation_type=relation.type,
            other_path=source_path,
            confidence=relation.confidence,
            justification=relation.justification,
        )

    def _relation_change(
        self, number: int, source_path: str, relation: ResolvedRelation, *, reason: str
    ) -> GraphChange:
        return GraphChange(
            change_id=f"c{number}",
            kind="relation",
            note_path=source_path,
            heading=RELATIONS_HEADING,
            line=render_relation_line(relation),
            dedupe_target=self._index.link_target(relation.target_path),
            relation_type=relation.type,
            other_path=relation.target_path,
            confidence=relation.confidence,
            justification=relation.justification,
            reason=reason,
        )

    # -------------------------------------------------------------- propose
    def propose(
        self, source_path: str, relations: list[RelationInput], *, backlinks: bool
    ) -> tuple[Proposal | None, list[RejectedRelation]]:
        """Proposal to relate an existing note to others. Writes nothing to the vault."""
        self._index.refresh()
        source = self._require_note(source_path)
        accepted, rejected = self.resolve_relations(relations, source_path=source.path)
        source_link = self._index.link_for(source.path)
        source_target = self._index.link_target(source.path)
        changes: list[GraphChange] = []
        counter = iter(range(1, 10_000))
        for relation in accepted:
            policy = self.backlink_policy(relation)
            reason = policy or "high-confidence relation"
            changes.append(
                self._relation_change(next(counter), source.path, relation, reason=reason)
            )
            if backlinks:
                change = self._backlink_change(
                    next(counter), source.path, source_link, source_target, relation
                )
                change.reason = reason
                changes.append(change)
        if not changes:
            return None, rejected
        proposal = Proposal(
            proposal_id=new_proposal_id(),
            source_path=source.path,
            status="pending",
            changes=changes,
        )
        self._save(proposal)
        return proposal, rejected

    def propose_note(self, path: str, content: str, *, reason: str, title: str) -> Proposal:
        proposal = Proposal(
            proposal_id=new_proposal_id(),
            source_path=path,
            status="pending",
            changes=[
                GraphChange(
                    change_id="c1",
                    kind="create_note",
                    note_path=path,
                    content=content,
                    reason=reason,
                    justification=f"New concept note '{title}'",
                )
            ],
        )
        self._save(proposal)
        return proposal

    # ---------------------------------------------------------------- apply
    async def apply(
        self, proposal_id: str, *, approved: bool, change_ids: list[str] | None = None
    ) -> Proposal:
        self._index.refresh()
        proposal = self.get(proposal_id)
        selected = (
            set(change_ids)
            if change_ids is not None
            else {c.change_id for c in proposal.changes}
        )
        unknown = selected - {c.change_id for c in proposal.changes}
        if unknown:
            raise VideoKnowledgeError(
                ErrorCode.VALIDATION_ERROR,
                f"Unknown change ids: {', '.join(sorted(unknown))}.",
                stage=Stage.KNOWLEDGE,
            )
        for change in proposal.changes:
            if change.change_id not in selected or change.status not in ("pending", "failed"):
                continue
            if approved:
                await self._apply_change(change)
            else:
                change.status = "rejected"
        proposal.status = _proposal_status(proposal.changes)
        self._save(proposal)
        await self._refresh_review_status(proposal.source_path)
        self._index.refresh()
        return proposal

    async def _apply_change(self, change: GraphChange) -> None:
        try:
            if change.kind == "create_note":
                await self._vault.create_note(change.note_path, change.content or "")
                change.status = "applied"
                return
            for attempt in range(2):
                note = self._vault.read_note(change.note_path)
                updated = insert_in_section(
                    note.text,
                    change.heading or "",
                    change.line or "",
                    dedupe_target=change.dedupe_target or "",
                    dedupe_marker=f"`{change.relation_type}`" if change.relation_type else None,
                )
                if updated is None:
                    change.status = "already_present"
                    return
                if change.kind == "relation" and change.dedupe_target:
                    updated = _sync_relation_frontmatter(
                        updated,
                        wikilink(change.dedupe_target),
                        change.relation_type,
                    )
                try:
                    await self._vault.replace_note(
                        change.note_path, updated, expected_sha256=note.sha256
                    )
                except VideoKnowledgeError as exc:
                    if exc.code == ErrorCode.CONFLICT and attempt == 0:
                        continue  # the note changed meanwhile: re-read and retry once
                    raise
                self._notify(change.note_path, note.sha256, updated)
                change.status = "applied"
                return
        except VideoKnowledgeError as exc:
            change.status = "failed"
            change.detail = f"{exc.code.value}: {exc.message}"
        except OSError as exc:
            change.status = "failed"
            change.detail = f"filesystem error: {exc.strerror or exc}"

    def notify_changed(self, path: str, old_sha: str, new_text: str) -> None:
        """Tell listeners about an edit another server component made to a note."""
        self._notify(path, old_sha, new_text)

    def _notify(self, path: str, old_sha: str, new_text: str) -> None:
        new_sha = sha256_text(new_text)
        for listener in self._listeners:
            try:
                listener(path, old_sha, new_sha)
            except Exception:
                logger.warning("note-change listener failed for %s", path, exc_info=True)

    async def _refresh_review_status(self, source_path: str) -> None:
        pending = [
            p
            for p in self.list_proposals(source_path=source_path)
            if any(c.status in ("pending", "failed") for c in p.changes)
        ]
        await self._set_review_status(source_path, "pending" if pending else "reviewed")

    async def _set_review_status(self, path: str, value: str) -> None:
        """Flip ``review_status`` on server-written articles (minimal, guarded edit)."""
        if not self._vault.exists(path):
            return
        note = self._vault.read_note(path)
        if note.properties.get("type") not in ARTICLE_NOTE_TYPES:
            return
        current = note.properties.get("review_status")
        if current == value or (value == "reviewed" and current in (None, "none")):
            return
        updated = frontmatter.set_scalar(note.text, "review_status", value)
        if updated is None:
            return
        try:
            await self._vault.replace_note(path, updated, expected_sha256=note.sha256)
        except VideoKnowledgeError as exc:
            logger.info("review_status of %s not updated: %s", path, exc.message)
            return
        self._notify(path, note.sha256, updated)

    # ------------------------------------------------------------ proposals
    def get(self, proposal_id: str) -> Proposal:
        data = self._repo.get_proposal(proposal_id)
        if data is None:
            raise VideoKnowledgeError(
                ErrorCode.PROPOSAL_NOT_FOUND,
                f"No proposal with id '{proposal_id}'.",
                recovery="Use list_graph_proposals to see pending proposals.",
                stage=Stage.KNOWLEDGE,
            )
        return Proposal.model_validate(data)

    def list_proposals(
        self, *, status: str | None = None, source_path: str | None = None
    ) -> list[Proposal]:
        return [
            Proposal.model_validate(p)
            for p in self._repo.list_proposals(status=status, source_path=source_path)
        ]

    def _save(self, proposal: Proposal) -> None:
        self._repo.save_proposal(
            proposal.proposal_id,
            proposal.source_path,
            proposal.status,
            [c.model_dump() for c in proposal.changes],
        )

    # ------------------------------------------------------ related documents
    def related_documents(
        self, path: str, *, relation_types: list[str] | None = None, include_links: bool = False
    ) -> list[RelatedDocument]:
        self._index.refresh()
        record = self._require_note(path)
        wanted = set(relation_types or [])
        found: dict[tuple[str, str | None, str], RelatedDocument] = {}

        def add(doc: RelatedDocument) -> None:
            if wanted and doc.relation_type is not None and doc.relation_type not in wanted:
                return
            key = (doc.direction, doc.relation_type, doc.path or fold(doc.target))
            current = found.get(key)
            if current is None or (not current.justification and doc.justification):
                found[key] = doc

        for rel in record.declared:
            target = self._index.resolve_link(rel.target)
            add(
                RelatedDocument(
                    direction=rel.direction,
                    relation_type=rel.type,
                    path=target.path if target else None,
                    target=rel.target,
                    justification=rel.justification or None,
                    origin=rel.origin,
                )
            )
        for other in self._index.records():
            if other.path == record.path:
                continue
            for rel in other.declared:
                if self._points_to(rel.target, record):
                    # Outgoing from the other note = incoming here, and vice versa.
                    direction = "incoming" if rel.direction == "outgoing" else "outgoing"
                    add(
                        RelatedDocument(
                            direction=direction,
                            relation_type=rel.type,
                            path=other.path,
                            target=self._index.link_target(other.path),
                            justification=rel.justification or None,
                            origin=f"{rel.origin} of {other.path}",
                        )
                    )
        if include_links:
            typed_paths = {d.path for d in found.values() if d.path}
            for link in dict.fromkeys(record.links):
                target = self._index.resolve_link(link)
                if target and target.path not in typed_paths and target.path != record.path:
                    add(
                        RelatedDocument(
                            direction="links_to", path=target.path, target=link, origin="wikilink"
                        )
                    )
            for other in self._index.inbound_links(record.path):
                if other.path not in typed_paths:
                    add(
                        RelatedDocument(
                            direction="linked_from",
                            path=other.path,
                            target=self._index.link_target(other.path),
                            origin="wikilink",
                        )
                    )
        order = {"outgoing": 0, "incoming": 1, "links_to": 2, "linked_from": 3}
        return sorted(
            found.values(),
            key=lambda d: (order[d.direction], d.relation_type or "", d.path or d.target),
        )

    def _points_to(self, target: str, record: NoteRecord) -> bool:
        resolved = self._index.resolve_link(target)
        return resolved is not None and resolved.path == record.path

    def _require_note(self, path: str) -> NoteRecord:
        record = self._index.get(path)
        if record is None:
            matches = self._index.resolve(path)
            if len(matches) == 1:
                return matches[0]
            raise VideoKnowledgeError(
                ErrorCode.NOTE_NOT_FOUND,
                f"Note not found: {path}" + (" (ambiguous name)" if len(matches) > 1 else ""),
                recovery="Use search_vault to get the exact vault-relative path.",
                stage=Stage.KNOWLEDGE,
            )
        return record


def new_proposal_id() -> str:
    return "prop_" + uuid.uuid4().hex[:12]


def _sync_relation_frontmatter(
    text: str, target_link: str, relation_type: str | None
) -> str:
    """Keep ``related_notes``, typed relation lists and ``has_contradictions`` in sync."""
    try:
        props, _, has_block = frontmatter.split(text)
    except frontmatter.FrontmatterError:
        return text
    if not has_block or props.get("type") not in ARTICLE_NOTE_TYPES:
        return text
    updated = text
    related = frontmatter.as_list(props.get("related_notes"))
    if target_link not in related:
        candidate = frontmatter.set_list(updated, "related_notes", [*related, target_link])
        if candidate is not None:
            updated = candidate
    if relation_type:
        typed = frontmatter.as_list(props.get(relation_type))
        if target_link not in typed:
            candidate = frontmatter.set_list(updated, relation_type, [*typed, target_link])
            if candidate is not None:
                updated = candidate
    if relation_type == "contradicts" and not props.get("has_contradictions"):
        candidate = frontmatter.set_scalar(updated, "has_contradictions", True, insert=True)
        if candidate is not None:
            updated = candidate
    return updated


def _proposal_status(changes: list[GraphChange]) -> str:
    statuses = {c.status for c in changes}
    if statuses <= {"rejected"}:
        return "rejected"
    if statuses & {"pending", "failed"}:
        done = statuses & {"applied", "already_present", "rejected"}
        return "partially_applied" if done else "pending"
    return "applied"
