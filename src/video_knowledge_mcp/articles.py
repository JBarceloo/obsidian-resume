"""Article and source-note persistence (use case behind ``save_article``).

The source note is the transcript of a video or the extracted text of a web
page (``platform == "web"``); everything else is shared.

Safety rules (SPEC §6, §17):
- the transcript written to the vault is the stored one, verbatim; the agent
  never passes transcript text;
- existing notes are never overwritten: an article is replaced only when it is
  byte-identical to what this server wrote last time, otherwise a revision
  note is created next to it;
- the transcript is written first and rolled back if the article fails.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Literal

from . import PIPELINE_VERSION
from .errors import ErrorCode, Stage, VideoKnowledgeError, input_error
from .jobs.manager import JobManager
from .jobs.repository import JobRecord
from .knowledge.graph import (
    RELATIONS_HEADING,
    GraphChange,
    GraphService,
    Proposal,
    new_proposal_id,
)
from .knowledge.index import VaultIndex, fold
from .knowledge.relations import (
    RejectedRelation,
    RelationInput,
    ResolvedRelation,
    render_relation_line,
)
from .knowledge.topics import TopicService
from .models import (
    ARTICLE_NOTE_TYPES,
    JobStatus,
    TranscriptResult,
    VideoMetadata,
    WebMetadata,
)
from .settings import Settings
from .transcription.caption_formats import format_timestamp
from .transcription.formatting import build_blocks
from .vault import frontmatter
from .vault.filesystem import FilesystemVault, sha256_text
from .vault.markdown import extract_wikilinks, remove_section, wikilink
from .vault.paths import safe_filename

logger = logging.getLogger(__name__)

SOURCE_HEADING = "Fuente"
SaveStatus = Literal["created", "exists", "updated", "revision_created"]
_TAG_INVALID = re.compile(r"[^\w/-]+", re.UNICODE)
_CHAPTER_HEADING = re.compile(
    r"^(?P<heading>#{2,6} .*?\S)\s*(?:·\s*)?\[(?P<stamp>(?:\d{1,2}:)?\d{1,2}:\d{2})\]\s*$"
)
ArticleType = Literal["informative", "tutorial", "interview", "talk", "review", "news", "other"]
SourceMetadata = VideoMetadata | WebMetadata
WEB_ARTICLE_TYPE = "web-article"
WEB_SOURCE_TYPE = "web-source"
# Fence languages kept in a web-source note; any other (e.g. dataviewjs, which a
# plugin would execute) becomes "text".
_SAFE_FENCE_LANGUAGES = frozenset(
    [
        "bash",
        "c",
        "clojure",
        "console",
        "cpp",
        "cs",
        "csharp",
        "css",
        "dart",
        "diff",
        "dockerfile",
        "elixir",
        "erlang",
        "fsharp",
        "go",
        "graphql",
        "haskell",
        "hcl",
        "html",
        "http",
        "ini",
        "java",
        "javascript",
        "js",
        "json",
        "jsx",
        "kotlin",
        "lua",
        "makefile",
        "markdown",
        "md",
        "nginx",
        "nim",
        "ocaml",
        "perl",
        "php",
        "plaintext",
        "powershell",
        "protobuf",
        "ps1",
        "python",
        "py",
        "r",
        "rb",
        "ruby",
        "rust",
        "scala",
        "scss",
        "sh",
        "shell",
        "sql",
        "svelte",
        "swift",
        "terraform",
        "text",
        "toml",
        "ts",
        "tsx",
        "typescript",
        "vue",
        "xml",
        "yaml",
        "yml",
        "zig",
    ]
)
# A fence line inside any container: indentation, quote markers and list markers.
_ANY_FENCE = re.compile(r"^((?:[ \t]*(?:>|[-*+][ \t]|\d{1,9}[.)][ \t]))*[ \t]*)(`{3,}|~{3,})(.*)$")
_INLINE_QUERY = re.compile(r"`(\s*\$?=)")
# The first character of every ``[[``, ``%%`` and ``<%`` pair, runs of three included.
_ACTIVE_PAIR = re.compile(r"\[(?=\[)|%(?=%)|<(?=%)")
_LANGUAGE_CODE = re.compile(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{1,8})*")
_ZWSP = "\u200b"
_ACTIVE_HTML = re.compile(
    r"<(?=/?\s*(?:script|iframe|object|embed|style|link|meta|form|input|button|frame|"
    r"frameset|svg|math|base)\b)",
    re.IGNORECASE,
)


@dataclass
class ArticleDraft:
    job_id: str
    title: str
    body: str
    summary: str
    topics: list[str]
    concepts: list[str]
    relations: list[RelationInput]
    draft_model: str
    language: str = "es"
    tags: list[str] = field(default_factory=list)
    update_existing: bool = False
    backlinks: bool = True
    article_type: ArticleType | None = None


@dataclass
class SaveOutcome:
    status: SaveStatus
    article_path: str
    transcript_path: str
    article_link: str
    transcript_link: str
    linked_relations: list[ResolvedRelation] = field(default_factory=list)
    pending_relations: list[ResolvedRelation] = field(default_factory=list)
    rejected_relations: list[RejectedRelation] = field(default_factory=list)
    applied_backlinks: list[GraphChange] = field(default_factory=list)
    created_topics: list[str] = field(default_factory=list)
    proposal: Proposal | None = None
    unresolved_links: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


@dataclass
class _ArticleTarget:
    path: str
    mode: Literal["create", "replace", "revision"]
    expected_sha256: str | None = None


class ArticleService:
    def __init__(
        self,
        settings: Settings,
        vault: FilesystemVault,
        index: VaultIndex,
        jobs: JobManager,
        graph: GraphService,
        topics: TopicService,
    ) -> None:
        self._settings = settings
        self._vault = vault
        self._index = index
        self._jobs = jobs
        self._graph = graph
        self._topics = topics
        graph.on_note_changed(self.track_rewrite)

    # ----------------------------------------------------------- lookups
    def find_existing(self, platform: str, video_id: str) -> dict[str, str] | None:
        """Paths of the article (and source note) already saved for a video or page."""
        article_type, source_type = _note_types(platform)
        self._index.refresh()
        articles = {r.path: r for r in self._index.find_by_source(platform, video_id, article_type)}
        if not articles:
            return None
        transcripts = {
            r.path for r in self._index.find_by_source(platform, video_id, note_type=source_type)
        }
        # Prefer the paths this server recorded most recently, then the original note.
        article_path = transcript_path = None
        for job in self._jobs.jobs_for_source(platform, video_id):
            result = job.result or {}
            if result.get("article_path") in articles:
                article_path = result["article_path"]
                if result.get("transcript_path") in transcripts:
                    transcript_path = result["transcript_path"]
                break
        if article_path is None:
            article_path = min(articles, key=lambda p: ("revision_of" in articles[p].properties, p))
        if transcript_path is None:
            linked = str(articles[article_path].properties.get("transcript") or "")
            candidates = [r.path for t in extract_wikilinks(linked) for r in self._index.resolve(t)]
            transcript_path = next((p for p in candidates if p in transcripts), None)
            if transcript_path is None and transcripts:
                transcript_path = sorted(transcripts)[0]
        result = {"article_path": article_path}
        if transcript_path:
            result["transcript_path"] = transcript_path
        if processed := articles[article_path].properties.get("processed_at"):
            result["processed_at"] = str(processed)
        return result

    # ------------------------------------------------------------- save
    async def save(self, draft: ArticleDraft) -> SaveOutcome:
        record, transcript, text_hash = self._jobs.transcript_for(draft.job_id, None)
        if record.metadata is None:
            raise VideoKnowledgeError(
                ErrorCode.JOB_NOT_READY, "The job has no metadata.", stage=Stage.WRITING
            )
        metadata: SourceMetadata = (
            WebMetadata.model_validate(record.metadata)
            if record.platform == "web"
            else VideoMetadata.model_validate(record.metadata)
        )
        body = self._clean_body(draft, transcript)

        existing = self.find_existing(metadata.platform, _source_id(metadata))
        if existing and not draft.update_existing:
            return self._already_saved(record, existing)

        resolved, rejected = self._graph.resolve_relations(
            draft.relations,
            source_path=existing["article_path"] if existing else None,
        )
        threshold = self._settings.knowledge.link_threshold
        linked = [r for r in resolved if r.confidence >= threshold]
        pending = [r for r in resolved if r.confidence < threshold]
        needs_review = bool(pending) or (
            draft.backlinks and any(self._graph.backlink_policy(r) for r in linked)
        )
        unresolved = [
            t for t in dict.fromkeys(extract_wikilinks(body)) if not self._index.resolve(t)
        ]

        topics = await self._topics.resolve(draft.topics)
        target, transcript_path = self._plan(metadata, draft, existing, record)
        article_link = wikilink(_stem(target.path))
        transcript_path, transcript_sha = await self._write_transcript(
            transcript_path, metadata, transcript, text_hash, article_link, draft
        )
        transcript_link = wikilink(_stem(transcript_path))
        revision_of = (
            self._index.link_for(existing["article_path"])
            if target.mode == "revision" and existing
            else None
        )
        content = self.render_article(
            draft,
            metadata,
            transcript,
            body,
            linked,
            transcript_link=transcript_link,
            review_pending=needs_review,
            topics=topics.values,
            revision_of=revision_of,
        )
        try:
            article_path = await self._write_article(target, content)
        except BaseException:
            if transcript_sha:
                await self._vault.delete_created_note(
                    transcript_path, expected_sha256=transcript_sha
                )
            raise
        status: SaveStatus = {
            "create": "created",
            "replace": "updated",
            "revision": "revision_created",
        }[target.mode]
        warnings = list(topics.warnings)
        if status == "revision_created" and existing:
            warnings.append(
                f"{existing['article_path']} was edited by hand, so it was left untouched and "
                f"the new version was saved as {article_path}."
            )
        if unresolved:
            warnings.append(
                "Links in the article body point to notes that do not exist yet: "
                + ", ".join(unresolved[:10])
            )
        self._index.refresh()
        self._complete(record, article_path, transcript_path, sha256_text(content))
        applied, proposal = await self._graph.link_article(
            article_path,
            linked,
            pending,
            backlinks=draft.backlinks,
            proposal_id=new_proposal_id(),
        )
        return SaveOutcome(
            status=status,
            article_path=article_path,
            transcript_path=transcript_path,
            article_link=self._index.link_for(article_path),
            transcript_link=self._index.link_for(transcript_path),
            linked_relations=linked,
            pending_relations=pending,
            rejected_relations=rejected,
            applied_backlinks=applied,
            proposal=proposal,
            unresolved_links=unresolved,
            warnings=warnings,
            created_topics=topics.created,
        )

    def _already_saved(self, record: JobRecord, existing: dict[str, str]) -> SaveOutcome:
        article_path = existing["article_path"]
        transcript_path = existing.get("transcript_path", "")
        self._complete(record, article_path, transcript_path, None)
        return SaveOutcome(
            status="exists",
            article_path=article_path,
            transcript_path=transcript_path,
            article_link=self._index.link_for(article_path),
            transcript_link=self._index.link_for(transcript_path) if transcript_path else "",
            warnings=[
                f"An article for this {'page' if record.platform == 'web' else 'video'} already "
                "exists; nothing was written. Pass update_existing=true only if the user "
                "explicitly asked for an update."
            ],
        )

    def _complete(self, record: JobRecord, article: str, transcript: str, sha: str | None) -> None:
        result = dict(record.result or {})
        result.update({"article_path": article, "transcript_path": transcript})
        if sha:
            result["article_sha256"] = sha
        self._jobs.mark(
            record.job_id,
            JobStatus.COMPLETED,
            progress=1.0,
            result=result,
            stage_message="Article saved",
        )

    # ------------------------------------------------------- validation
    def _clean_body(self, draft: ArticleDraft, transcript: TranscriptResult) -> str:
        body = draft.body.replace("\r\n", "\n").strip()
        if body.startswith("---"):
            raise input_error(
                "article_markdown must not include frontmatter; pass metadata as arguments."
            )
        lines = body.splitlines()
        if lines and lines[0].startswith("# "):
            body = "\n".join(lines[1:]).strip()
        for managed in (RELATIONS_HEADING, SOURCE_HEADING):
            body = remove_section(body, managed).strip()
        minimum = min(1200, max(200, len(transcript.text) // 2))
        if len(body) < minimum:
            raise input_error(
                f"The article body has {len(body)} characters; at least {minimum} are expected "
                "for this transcript. Write a developed article, not a summary.",
                recovery="Develop the author's arguments section by section (see "
                "get_article_guidelines).",
            )
        if body.count("\n## ") + body.startswith("## ") < 2:
            raise input_error(
                "The article needs at least two '## ' sections (e.g. Introducción, Desarrollo)."
            )
        return body + "\n"

    def track_rewrite(self, path: str, old_sha: str, new_sha: str) -> None:
        """Keep the recorded hash in sync when the server itself edits an article.

        Without this, a backlink or review-status edit made by the server would
        make the next update look like a manual edit and create a revision.
        """
        record = self._index.get(path)
        if record is None:
            self._index.refresh()
            record = self._index.get(path)
        if record is None or record.note_type not in ARTICLE_NOTE_TYPES:
            return
        platform = str(record.properties.get("source_platform") or "")
        video_id = str(record.properties.get("source_id") or "")
        for job in self._jobs.jobs_for_source(platform, video_id):
            result = dict(job.result or {})
            if result.get("article_path") == path and result.get("article_sha256") == old_sha:
                result["article_sha256"] = new_sha
                self._jobs.record_result(job.job_id, result)

    # ------------------------------------------------------------ paths
    def _plan(
        self,
        metadata: SourceMetadata,
        draft: ArticleDraft,
        existing: dict[str, str] | None,
        record: JobRecord,
    ) -> tuple[_ArticleTarget, str]:
        cfg = self._settings.vault
        web = isinstance(metadata, WebMetadata)
        if existing:
            article = existing["article_path"]
            transcript = existing.get("transcript_path") or self._source_note_path(
                _stem(article), web=web
            )
            note = self._vault.read_note(article)
            recorded = self._recorded_sha(record, article)
            if recorded and note.sha256 == recorded:
                return _ArticleTarget(article, "replace", recorded), transcript
            base = re.sub(r" \(rev \d+\)$", "", article.removesuffix(".md"))
            revision = 2
            while self._vault.exists(f"{base} (rev {revision}).md"):
                revision += 1
            return _ArticleTarget(f"{base} (rev {revision}).md", "revision"), transcript
        stem = safe_filename(draft.title, max_length=100)
        if self._taken(f"{cfg.articles_dir}/{stem}.md") or self._taken(
            self._source_note_path(stem, web=web)
        ):
            stem = f"{stem} - {safe_filename(_source_id(metadata), max_length=24)}"
        return (
            _ArticleTarget(f"{cfg.articles_dir}/{stem}.md", "create"),
            self._source_note_path(stem, web=web),
        )

    def _taken(self, path: str) -> bool:
        """A path is taken if the file exists or its stem would make links ambiguous."""
        key = fold(_stem(path))
        return self._vault.exists(path) or any(fold(r.stem) == key for r in self._index.records())

    def _source_note_path(self, stem: str, *, web: bool) -> str:
        cfg = self._settings.vault
        if web:
            return f"{cfg.web_sources_dir}/{stem} - Source.md"
        return f"{cfg.transcripts_dir}/{stem} - Transcript.md"

    def _recorded_sha(self, record: JobRecord, path: str) -> str | None:
        for job in self._jobs.jobs_for_source(record.platform, record.video_id):
            result = job.result or {}
            if result.get("article_path") == path and result.get("article_sha256"):
                return str(result["article_sha256"])
        return None

    # ------------------------------------------------------------ writes
    async def _write_transcript(
        self,
        path: str,
        metadata: SourceMetadata,
        transcript: TranscriptResult,
        text_hash: str,
        article_link: str,
        draft: ArticleDraft,
    ) -> tuple[str, str | None]:
        """Write the transcript unless an identical one exists.

        Returns ``(path, sha256)``; the sha is ``None`` when nothing was created.
        """
        base = re.sub(r" \(rev \d+\)$", "", path.removesuffix(".md"))
        candidate, revision = path, 1
        while self._vault.exists(candidate):
            note = self._vault.read_note(candidate)
            same_source = (
                str(note.properties.get("source_platform")) == metadata.platform
                and str(note.properties.get("source_id")) == _source_id(metadata)
            )
            if same_source and note.properties.get("text_sha256") == text_hash:
                return candidate, None
            if not same_source:
                raise VideoKnowledgeError(
                    ErrorCode.NOTE_EXISTS,
                    f"{candidate} belongs to another note; refusing to overwrite it.",
                    stage=Stage.WRITING,
                )
            revision += 1
            candidate = f"{base} (rev {revision}).md"
        if isinstance(metadata, WebMetadata):
            content = self.render_web_source(metadata, transcript, text_hash, article_link, draft)
        else:
            content = self.render_transcript(metadata, transcript, text_hash, article_link, draft)
        created = await self._vault.create_note(candidate, content)
        return created, sha256_text(content)

    async def _write_article(self, target: _ArticleTarget, content: str) -> str:
        if target.mode == "replace" and target.expected_sha256:
            return await self._vault.replace_note(
                target.path, content, expected_sha256=target.expected_sha256
            )
        try:
            return await self._vault.create_note(target.path, content)
        except VideoKnowledgeError as exc:
            if exc.code != ErrorCode.NOTE_EXISTS:
                raise
            raise VideoKnowledgeError(
                ErrorCode.CONFLICT,
                "The article path was taken concurrently; call save_article again.",
                stage=Stage.WRITING,
                retryable=True,
            ) from exc

    # --------------------------------------------------------- rendering
    def render_article(
        self,
        draft: ArticleDraft,
        metadata: SourceMetadata,
        transcript: TranscriptResult,
        body: str,
        relations: list[ResolvedRelation],
        *,
        transcript_link: str,
        review_pending: bool = False,
        topics: list[str] | None = None,
        revision_of: str | None = None,
    ) -> str:
        typed: dict[str, list[str]] = {}
        for relation in relations:
            typed.setdefault(relation.type, []).append(relation.target_link)
        web = isinstance(metadata, WebMetadata)
        properties: dict[str, Any] = {
            "type": WEB_ARTICLE_TYPE if web else "video-article",
            "article_type": draft.article_type,
            "title": draft.title,
            "source_title": metadata.title,
            "source_url": metadata.canonical_url,
            "source_platform": metadata.platform,
            "source_id": _source_id(metadata),
            "creator": metadata.author if web else metadata.creator,
            "creator_url": None if web else _safe_url(metadata.creator_url),
            "site_name": metadata.site_name if web else None,
            "published_at": _as_date(metadata.published_at),
            "processed_at": date.today(),
            "language": draft.language,
            "duration_seconds": None if web else metadata.duration_seconds,
            "transcription_method": transcript.method,
            "transcription_provider": transcript.provider,
            "transcription_model": transcript.model,
            "captions_kind": transcript.captions_kind,
            "draft_model": draft.draft_model,
            "summary": draft.summary,
            "topics": draft.topics if topics is None else topics,
            "concepts": draft.concepts,
            "related_notes": list(dict.fromkeys(r.target_link for r in relations)),
            **typed,
            "transcript": transcript_link,
            "tags": _tags(
                ["media/web" if web else "media/video", f"source/{metadata.platform}", *draft.tags]
            ),
            "status": "processed",
            "review_status": "pending" if review_pending else "none",
            "revision_of": revision_of,
            "has_contradictions": any(r.type == "contradicts" for r in relations) or None,
            "pipeline_version": PIPELINE_VERSION,
        }
        if not web:
            body = _link_chapter_timestamps(body, metadata)
        parts = [frontmatter.dump(properties), f"\n# {draft.title}\n\n", body.strip(), "\n"]
        if relations:
            parts.append(f"\n## {RELATIONS_HEADING}\n\n")
            parts.append("\n".join(render_relation_line(r) for r in relations) + "\n")
        parts.append(f"\n## {SOURCE_HEADING}\n\n")
        if web:
            parts.append(_web_source_section(metadata, transcript, transcript_link))
        else:
            parts.append(_source_section(metadata, transcript, transcript_link))
        return "".join(parts)

    def render_transcript(
        self,
        metadata: VideoMetadata,
        transcript: TranscriptResult,
        text_hash: str,
        article_link: str,
        draft: ArticleDraft,
    ) -> str:
        properties: dict[str, Any] = {
            "type": "video-transcript",
            "title": f"{draft.title} - Transcript",
            "source_title": metadata.title,
            "source_url": metadata.canonical_url,
            "source_platform": metadata.platform,
            "source_id": metadata.video_id,
            "creator": metadata.creator,
            "published_at": _as_date(metadata.published_at),
            "processed_at": date.today(),
            "language": _language_code(transcript.language),
            "transcription_method": transcript.method,
            "transcription_provider": transcript.provider,
            "transcription_model": transcript.model,
            "captions_kind": transcript.captions_kind,
            "segments": len(transcript.segments),
            "text_sha256": text_hash,
            "article": article_link,
            "tags": ["media/transcript", f"source/{metadata.platform}"],
        }
        provider = transcript.provider + (
            f" ({transcript.captions_kind})" if transcript.captions_kind else ""
        )
        info = [
            "> [!info] Transcripción original",
            f"> Idioma: {_language_code(transcript.language) or 'desconocido'} · Método: "
            f"{transcript.method} · Proveedor: {provider}",
            f"> Texto en el idioma original, sin traducir ni corregir. Artículo: {article_link}",
            *(f"> {_neutralize_web(note)}" for note in transcript.notes),
        ]
        lines = []
        for block in build_blocks(transcript.segments):
            stamp = format_timestamp(block.start, always_hours=block.start >= 3600)
            if metadata.platform == "youtube":
                stamp = f"[{stamp}]({metadata.canonical_url}&t={int(block.start)}s)"
            else:
                stamp = f"[{stamp}]"
            speaker = f"**{_neutralize_web(block.speaker)}:** " if block.speaker else ""
            lines.append(f"{stamp} {speaker}{_neutralize_web(block.text)}")
        body = (
            f"\n# {_neutralize_web(metadata.title)} — Transcripción\n\n"
            + "\n".join(info)
            + "\n\n"
            + "\n\n".join(lines)
            + "\n"
        )
        return frontmatter.dump(properties) + body

    def render_web_source(
        self,
        metadata: WebMetadata,
        transcript: TranscriptResult,
        text_hash: str,
        article_link: str,
        draft: ArticleDraft,
    ) -> str:
        """The extracted page Markdown, kept as is apart from neutralized active content."""
        properties: dict[str, Any] = {
            "type": WEB_SOURCE_TYPE,
            "title": f"{draft.title} - Source",
            "source_title": metadata.title,
            "source_url": metadata.canonical_url,
            "source_platform": metadata.platform,
            "source_id": metadata.page_id,
            "creator": metadata.author,
            "site_name": metadata.site_name,
            "published_at": _as_date(metadata.published_at),
            "processed_at": date.today(),
            "language": _language_code(transcript.language),
            "transcription_method": transcript.method,
            "transcription_provider": transcript.provider,
            "blocks": len(transcript.segments),
            "text_sha256": text_hash,
            "article": article_link,
            "tags": ["media/web-source", f"source/{metadata.platform}"],
        }
        page = _safe_url(metadata.canonical_url)
        info = [
            "> [!info] Texto original de la página",
            f"> Idioma: {_language_code(transcript.language) or 'desconocido'} · Extraído con "
            f"{transcript.provider}" + (f" · [Página original]({page})" if page else ""),
            f"> Texto en el idioma original, sin traducir ni corregir. Artículo: {article_link}",
        ]
        text = _neutralize_markdown("\n\n".join(s.text for s in transcript.segments))
        body = (
            f"\n# {_neutralize_web(metadata.title)} — Texto original\n\n"
            + "\n".join(info)
            + "\n\n"
            + text
            + "\n"
        )
        return frontmatter.dump(properties) + body


def _note_types(platform: str) -> tuple[str, str]:
    """(article type, source-note type) written for a platform."""
    if platform == "web":
        return WEB_ARTICLE_TYPE, WEB_SOURCE_TYPE
    return "video-article", "video-transcript"


def _source_id(metadata: SourceMetadata) -> str:
    return metadata.page_id if isinstance(metadata, WebMetadata) else metadata.video_id


def _neutralize_markdown(text: str) -> str:
    """Untrusted page Markdown keeps its look but cannot act inside the vault.

    Every line gets the same treatment, inside code or not, so the result does not
    depend on guessing code regions the way Obsidian's parser would:
    - a code fence in any container (list, quote, callout) whose language a plugin
      could run (e.g. dataviewjs) becomes "text";
    - a zero-width space breaks wikilinks and embeds (``[[``), ``%%`` comments,
      Templater tags (``<%``), Dataview inline queries (`` `= `` / `` `$= ``) and
      active HTML tags. It is invisible, so the text reads the same.
    """
    out: list[str] = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = _ANY_FENCE.sub(_safe_fence_language, line)
        line = _INLINE_QUERY.sub(f"`{_ZWSP}\\1", line)
        line = _ACTIVE_PAIR.sub(lambda m: m.group() + _ZWSP, line)
        out.append(_ACTIVE_HTML.sub(f"<{_ZWSP}", line))
    return "\n".join(out)


def _is_fence(marks: str, info: str) -> bool:
    """CommonMark: a backtick fence cannot have a backtick in its info string."""
    return not (marks[0] == "`" and "`" in info)


def _safe_fence_language(match: re.Match[str]) -> str:
    prefix, marks, info = match.groups()
    words = info.strip().split()
    if not _is_fence(marks, info) or not words or words[0].lower() in _SAFE_FENCE_LANGUAGES:
        return match.group(0)
    return f"{prefix}{marks}text"


def _as_date(value: str | None) -> date | str | None:
    """Unquoted YAML dates, so Obsidian and Bases treat them as Date properties."""
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return value


def _stem(path: str) -> str:
    return path.rsplit("/", 1)[-1].removesuffix(".md")


def _tags(values: list[str]) -> list[str]:
    tags = []
    for value in values:
        tag = _TAG_INVALID.sub("-", value.strip().lstrip("#").replace(" ", "-")).strip("-/")
        if tag and not tag.isdigit():
            tags.append(tag.lower())
    return list(dict.fromkeys(tags))


def _neutralize_web(text: str | None) -> str:
    """Untrusted page metadata: one line, and nothing a plugin could run."""
    return _neutralize_markdown(_neutralize(text))


def _language_code(value: str | None) -> str | None:
    """A page's declared language, kept only when it looks like a language tag."""
    value = (value or "").strip()
    return value if _LANGUAGE_CODE.fullmatch(value) else None


def _neutralize(text: str | None) -> str:
    """Untrusted text: one line (any line separator), no links, embeds or comments."""
    flat = " ".join((text or "").split())
    return flat.replace("[[", "\\[\\[").replace("]]", "\\]\\]").replace("%%", "\\%\\%")


def _link_chapter_timestamps(body: str, metadata: VideoMetadata) -> str:
    """Move a trailing `[MM:SS]` off a heading into a chapter line below it.

    Headings stay clean so `[[Note#Heading]]` links keep working; on YouTube the chapter
    line opens the video at that second. Code fences are left untouched.
    """
    out: list[str] = []
    fenced = False
    for line in body.split("\n"):
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
        match = None if fenced else _CHAPTER_HEADING.match(line)
        if not match:
            out.append(line)
            continue
        stamp = match["stamp"]
        seconds = 0
        for part in stamp.split(":"):
            seconds = seconds * 60 + int(part)
        if metadata.platform == "youtube":
            chapter = f"[▶ {stamp}]({metadata.canonical_url}&t={seconds}s)"
        else:
            chapter = f"▶ {stamp}"
        out.extend([match["heading"], "", chapter])
    return "\n".join(out)


def _safe_url(url: str | None) -> str | None:
    """Only plain http(s) URLs without spaces or Markdown-breaking characters."""
    if url and re.fullmatch(r"https?://[^\s()<>\[\]]+", url):
        return url
    return None


def _source_section(
    metadata: VideoMetadata, transcript: TranscriptResult, transcript_link: str
) -> str:
    creator = _neutralize(metadata.creator).replace("[", "(").replace("]", ")") or "desconocido"
    if creator_url := _safe_url(metadata.creator_url):
        creator = f"[{creator}]({creator_url})"
    method = {"captions": "subtítulos", "provider": "proveedor externo", "local": "local"}[
        transcript.method
    ]
    detail = transcript.provider
    if transcript.captions_kind:
        detail += ", manuales" if transcript.captions_kind == "manual" else ", automáticos"
    if transcript.model:
        detail += f", {transcript.model}"
    lines = [
        f"- Vídeo original: [Ver vídeo]({metadata.canonical_url})",
        f"- Autor/canal: {creator}",
    ]
    if metadata.published_at:
        lines.append(f"- Publicación: {metadata.published_at}")
    if metadata.duration_seconds:
        lines.append(f"- Duración: {format_timestamp(metadata.duration_seconds)}")
    lines.append(f"- Transcripción: {transcript_link} ({method}: {detail})")
    return "\n".join(lines) + "\n"


def _web_source_section(
    metadata: WebMetadata, transcript: TranscriptResult, source_link: str
) -> str:
    author = _neutralize_web(metadata.author).replace("[", "(").replace("]", ")") or "desconocido"
    page = _safe_url(metadata.canonical_url)
    lines = [
        f"- Artículo original: [Leer artículo]({page})"
        if page
        else f"- Artículo original: {_neutralize(metadata.canonical_url)}",
        f"- Autor: {author}",
    ]
    if metadata.site_name:
        lines.append(f"- Sitio: {_neutralize_web(metadata.site_name)}")
    if metadata.published_at:
        lines.append(f"- Publicación: {metadata.published_at}")
    lines.append(f"- Texto extraído: {source_link} ({transcript.provider})")
    return "\n".join(lines) + "\n"
