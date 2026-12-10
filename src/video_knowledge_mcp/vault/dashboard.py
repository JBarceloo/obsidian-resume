"""Obsidian Base (``.base``) listing video articles (SPEC §10).

The Base only reads real note properties; it shows no computed metrics. An
existing dashboard is never overwritten.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from ..settings import Settings
from .paths import VaultPaths

DASHBOARD_NAME = "Video Library.base"

# The generated type filter, before and after web articles were added. The
# ``upgrade-bases`` command swaps exactly OLD_TYPE_FILTER for NEW_TYPE_FILTER.
OLD_TYPE_FILTER = """\
    - 'type == "video-article"'
"""
NEW_TYPE_FILTER = """\
    - or:
        - 'type == "video-article"'
        - 'type == "web-article"'
"""
# Obsidian rewrites a Base it saves and drops the quotes YAML does not need,
# so each generated filter is also recognized in that unquoted form.
OLD_TYPE_FILTERS = (OLD_TYPE_FILTER, OLD_TYPE_FILTER.replace("'", ""))
NEW_TYPE_FILTERS = (NEW_TYPE_FILTER, NEW_TYPE_FILTER.replace("'", ""))

DASHBOARD_TEMPLATE = f"""\
filters:
  and:
{NEW_TYPE_FILTER}    - 'file.ext == "md"'

properties:
  note.title:
    displayName: "Título"
  note.source_platform:
    displayName: "Plataforma"
  note.creator:
    displayName: "Autor/canal"
  note.published_at:
    displayName: "Publicado"
  note.processed_at:
    displayName: "Procesado"
  note.topics:
    displayName: "Temas"
  note.concepts:
    displayName: "Conceptos"
  note.status:
    displayName: "Estado"
  note.review_status:
    displayName: "Revisión"
  note.transcription_method:
    displayName: "Transcripción"
  note.draft_model:
    displayName: "Modelo"
  note.related_notes:
    displayName: "Relacionadas"

views:
  - type: table
    name: "Todos los artículos"
    order:
      - file.name
      - source_platform
      - creator
      - published_at
      - processed_at
      - topics
      - status
      - transcription_method
      - draft_model
    sort:
      - property: processed_at
        direction: DESC

  - type: table
    name: "Más recientes"
    limit: 20
    order:
      - file.name
      - creator
      - processed_at
      - summary
    sort:
      - property: processed_at
        direction: DESC

  - type: table
    name: "Por plataforma"
    groupBy:
      property: source_platform
      direction: ASC
    order:
      - file.name
      - creator
      - published_at
    sort:
      - property: published_at
        direction: DESC

  - type: table
    name: "Por tipo"
    groupBy:
      property: article_type
      direction: ASC
    order:
      - file.name
      - creator
      - published_at

  - type: table
    name: "Por tema"
    groupBy:
      property: topics
      direction: ASC
    order:
      - file.name
      - concepts
      - processed_at

  - type: table
    name: "Por creador"
    groupBy:
      property: creator
      direction: ASC
    order:
      - file.name
      - source_platform
      - published_at

  - type: table
    name: "Pendientes de revisión"
    filters:
      and:
        - 'review_status == "pending"'
    order:
      - file.name
      - processed_at
      - related_notes

  - type: table
    name: "Con relaciones"
    filters:
      and:
        - 'related_notes'
    order:
      - file.name
      - related_notes
      - concepts

  - type: table
    name: "Posibles contradicciones"
    filters:
      and:
        - 'has_contradictions == true'
    order:
      - file.name
      - contradicts
      - processed_at
"""


def ensure_dashboard(settings: Settings) -> str | None:
    """Create the dashboard if absent. Returns its vault path, or None if it existed."""
    root = settings.require_vault()
    paths = VaultPaths(root, settings.vault.excluded_folders)
    rel = f"{settings.vault.dashboards_dir}/{DASHBOARD_NAME}"
    target = paths.resolve(rel, for_write=True, suffixes=(".base",))
    if target.exists():
        return None
    target.parent.mkdir(parents=True, exist_ok=True)
    target = paths.resolve(rel, for_write=True, suffixes=(".base",))  # re-check after mkdir
    fd, temp = tempfile.mkstemp(prefix=".vk-", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:  # LF on Windows too
            handle.write(DASHBOARD_TEMPLATE)
        os.link(temp, target)  # never clobbers a dashboard created meanwhile
    except FileExistsError:
        return None
    finally:
        Path(temp).unlink(missing_ok=True)
    return rel
