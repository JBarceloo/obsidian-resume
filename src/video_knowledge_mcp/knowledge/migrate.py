"""One-off migration: link the ``topics`` of existing notes to topic hubs.

Only server-generated articles (``type: video-article``) and concept notes are
touched, and only their ``topics`` property, with a hash-guarded minimal edit.
Articles get their plain topic names turned into hub links; concepts in a topic
folder get that folder's topic. Missing hubs are created. Running it twice is a
no-op.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ..errors import VideoKnowledgeError
from ..vault import frontmatter
from .topics import TopicResolution

if TYPE_CHECKING:
    from ..container import AppContainer

logger = logging.getLogger(__name__)


@dataclass
class MigrationReport:
    changed: list[str] = field(default_factory=list)
    hubs: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)  # "path: reason"
    warnings: list[str] = field(default_factory=list)


async def link_topics(app: AppContainer, *, dry_run: bool) -> MigrationReport:
    report = MigrationReport()
    app.articles  # noqa: B018 - registers the article-hash listener before any edit
    app.index.refresh()
    for record in sorted(app.index.records(), key=lambda r: r.path):
        current = record.list_property("topics")
        if record.note_type == "video-article":
            wanted = current
        elif record.note_type == "concept" and not current:
            topic = app.topics.folder_topic(record.path)
            wanted = [topic] if topic else []
        else:
            continue
        if not wanted or (wanted == current and all(v.startswith("[[") for v in wanted)):
            continue
        resolution = await app.topics.resolve(wanted, create=not dry_run)
        report.warnings += resolution.warnings
        if dry_run:
            would_create = _would_create(resolution, wanted)
            report.hubs += would_create
            if resolution.values != current or would_create:
                report.changed.append(record.path)
            continue
        report.hubs += [_hub_name(p) for p in resolution.created]
        if resolution.values == current:
            continue
        if await _rewrite(app, record.path, resolution.values, report):
            report.changed.append(record.path)
    report.hubs = list(dict.fromkeys(report.hubs))
    return report


async def _rewrite(
    app: AppContainer, path: str, values: list[str], report: MigrationReport
) -> bool:
    note = app.vault.read_note(path)
    updated = frontmatter.set_list(note.text, "topics", values)
    if updated is None:
        report.skipped.append(f"{path}: no frontmatter block")
        return False
    try:
        await app.vault.replace_note(path, updated, expected_sha256=note.sha256)
    except VideoKnowledgeError as exc:
        report.skipped.append(f"{path}: {exc.message}")
        return False
    app.graph.notify_changed(path, note.sha256, updated)
    return True


def _would_create(resolution: TopicResolution, wanted: list[str]) -> list[str]:
    blocked = " ".join(resolution.warnings)
    return [
        value
        for value in resolution.values
        if not value.startswith("[[") and value in wanted and f"'{value}'" not in blocked
    ]


def _hub_name(path: str) -> str:
    return path.rsplit("/", 1)[-1].removesuffix(".md")
