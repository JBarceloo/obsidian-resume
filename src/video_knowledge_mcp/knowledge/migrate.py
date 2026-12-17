"""One-off migration: link the ``topics`` of existing notes to topic hubs.

Only server-generated articles (``type: video-article``) and concept notes are
touched, and only their ``topics`` property, with a hash-guarded minimal edit.
Articles get their plain topic names turned into hub links; concepts in a topic
folder get that folder's topic. Missing hubs are created. Running it twice is a
no-op.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ..errors import ErrorCode, VideoKnowledgeError
from ..models import ARTICLE_NOTE_TYPES
from ..vault import frontmatter
from ..vault.dashboard import (
    DASHBOARD_NAME,
    NEW_TYPE_FILTER,
    NEW_TYPE_FILTERS,
    OLD_TYPE_FILTERS,
)
from ..vault.filesystem import sha256_text
from .topics import CONCEPTS_SECTION, SYNTHESES_HEADING, SYNTHESES_SECTION, TopicResolution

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
        if record.note_type in ARTICLE_NOTE_TYPES:
            wanted = current
        elif record.note_type == "concept":
            if current:
                wanted = current
            else:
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


@dataclass
class BasesReport:
    """Outcome per target: ``path -> status`` (see the ``BASES_*`` constants)."""

    results: dict[str, str] = field(default_factory=dict)

    def paths(self, status: str) -> list[str]:
        return [p for p, s in self.results.items() if s == status]

    @property
    def has_problems(self) -> bool:
        return any(s in (BASES_CONFLICT, BASES_ERROR) for s in self.results.values())


BASES_UPGRADED = "upgraded"
BASES_WOULD_UPGRADE = "would upgrade"
BASES_UP_TO_DATE = "up to date"
BASES_CUSTOMIZED = "skipped (customized)"
BASES_MISSING = "missing"
BASES_CONFLICT = "conflict (changed while upgrading, skipped)"
BASES_ERROR = "error"
BASES_NOT_UTF8 = "skipped (not valid UTF-8)"


async def upgrade_bases(app: AppContainer, *, dry_run: bool) -> BasesReport:
    """Make the generated dashboard and topic hubs list web articles and syntheses.

    Only the generated top-level filter line (quoted, or unquoted as Obsidian
    re-saves it) is replaced, and a hub that still ends with the generated
    Conceptos section gets the Síntesis section appended. A file where either
    part does not match the generated text (a customized one) is left untouched.
    Writes are guarded by the sha256 read just before the edit.
    """
    report = BasesReport()
    vault_settings = app.settings.vault
    dashboard = f"{vault_settings.dashboards_dir.rstrip('/')}/{DASHBOARD_NAME}"
    targets: list[tuple[str, tuple[str, ...]]] = []
    try:
        dashboard_exists = app.vault.paths.resolve(dashboard, suffixes=(".base",)).is_file()
    except VideoKnowledgeError:  # e.g. a symlink that leaves the vault
        report.results[dashboard] = BASES_ERROR
    else:
        if dashboard_exists:
            targets.append((dashboard, (".base",)))
        else:
            report.results[dashboard] = BASES_MISSING
    topics_root = vault_settings.topics_dir.rstrip("/") + "/"
    for path in app.vault.iter_note_paths():
        if not path.startswith(topics_root):
            continue
        try:
            note = app.vault.read_note(path)
        except VideoKnowledgeError:
            report.results[path] = BASES_ERROR
            continue
        if note.properties.get("type") == "topic":
            targets.append((path, (".md",)))
    for path, suffixes in targets:
        try:
            report.results[path] = await _upgrade_one(app, path, suffixes, dry_run)
        except VideoKnowledgeError:
            report.results[path] = BASES_ERROR
    return report


async def _upgrade_one(
    app: AppContainer, path: str, suffixes: tuple[str, ...], dry_run: bool
) -> str:
    # Work on the exact bytes: read_note replaces invalid bytes, and writing that
    # back would change more than the filter.
    raw_bytes = app.vault.paths.resolve(path, suffixes=suffixes).read_bytes()
    try:
        raw = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return BASES_NOT_UTF8
    newline = "\r\n" if "\r\n" in raw else "\n"
    lines = raw.split(newline)
    changes = [_filter_change(lines, newline)]
    if suffixes == (".md",):
        changes.append(_syntheses_change(lines, newline))
    if any(change == CUSTOMIZED for change in changes):
        return BASES_CUSTOMIZED
    if not any(changes):
        return BASES_UP_TO_DATE
    if dry_run:
        return BASES_WOULD_UPGRADE
    # Last change first: the Síntesis append works on indexes past the filter.
    for change in reversed(changes):
        if callable(change):
            change(lines)
    updated = newline.join(lines)
    expected = sha256_text(raw)  # read_note keeps the original line endings
    try:
        await app.vault.replace_note(path, updated, expected_sha256=expected, suffixes=suffixes)
    except VideoKnowledgeError as exc:
        return BASES_CONFLICT if exc.code == ErrorCode.CONFLICT else BASES_ERROR
    if suffixes == (".md",):
        app.graph.notify_changed(path, expected, updated)
    return BASES_UPGRADED


CUSTOMIZED = "customized"
Change = Callable[[list[str]], None]


def _filter_change(lines: list[str], newline: str) -> Change | str | None:
    """Swap the generated top-level type filter (``None`` when already new)."""
    # Match whole lines only: a filter nested deeper (an inner ``or`` or a view
    # filter) must not count as the top-level generated one.
    framed = newline + newline.join(lines) + newline
    if any(newline + new.replace("\n", newline) in framed for new in NEW_TYPE_FILTERS):
        return None
    old_lines = {old.removesuffix("\n") for old in OLD_TYPE_FILTERS}
    hits = [index for index, text in enumerate(lines) if text in old_lines]
    if len(hits) != 1:
        return CUSTOMIZED
    new_lines = NEW_TYPE_FILTER.removesuffix("\n").split("\n")

    def apply(target: list[str]) -> None:
        target[hits[0] : hits[0] + 1] = new_lines

    return apply


def _syntheses_change(lines: list[str], newline: str) -> Change | str | None:
    """Append the Síntesis section to a hub that still ends with the generated Conceptos."""
    if any(text.strip() == SYNTHESES_HEADING for text in lines):
        return None
    while lines and lines[-1] == "":
        lines = lines[:-1]
    tail = [*CONCEPTS_SECTION.removesuffix("\n").split("\n")]
    if lines[-len(tail) :] != tail and lines[-len(tail) :] != [t.replace("'", "") for t in tail]:
        return CUSTOMIZED
    keep = len(lines)
    section = SYNTHESES_SECTION.split("\n")  # ends with "" so the file ends with a newline

    def apply(target: list[str]) -> None:
        target[keep:] = ["", *section]

    return apply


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
