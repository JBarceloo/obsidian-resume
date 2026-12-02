"""Normalization of yt-dlp info dictionaries and caption track selection."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from ..models import CaptionTrack, Chapter, VideoMetadata, VideoRef

_DESCRIPTION_LIMIT = 4000
# Order of preference when several caption formats are available.
CAPTION_FORMAT_PREFERENCE = ("json3", "vtt", "srt")


def base_language(code: str | None) -> str | None:
    if not code:
        return None
    return code.split("-")[0].split("_")[0].lower() or None


def _format_date(value: Any) -> str | None:
    text = str(value or "")
    if len(text) == 8 and text.isdigit():
        return f"{text[:4]}-{text[4:6]}-{text[6:]}"
    return None


def _clean_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def caption_tracks(info: Mapping[str, Any]) -> list[CaptionTrack]:
    """Return manual tracks plus non-translated automatic tracks.

    YouTube exposes ~150 machine-translated automatic tracks per video. Only the
    original-language ASR track (``xx-orig`` or the plain ``xx`` matching it) is
    a faithful transcript; translations are flagged and listed only when they
    match nothing else.
    """
    original = base_language(_clean_str(info.get("language")))
    tracks: list[CaptionTrack] = []

    for lang, formats in (info.get("subtitles") or {}).items():
        if lang == "live_chat":
            continue
        tracks.append(
            CaptionTrack(
                language=lang,
                kind="manual",
                formats=_formats(formats),
                name=_track_name(formats),
                is_original_language=(base_language(lang) == original) if original else None,
            )
        )

    automatic: Mapping[str, Any] = info.get("automatic_captions") or {}
    orig_keys = [key for key in automatic if key.endswith("-orig")]
    # The declared spoken language wins. Videos with auto-dubbed audio expose one
    # "xx-orig" ASR track per audio language, so "-orig" alone is not proof.
    if original is not None:
        original_auto: str | None = original
    elif len(orig_keys) == 1:
        original_auto = base_language(orig_keys[0].removesuffix("-orig"))
    else:
        original_auto = None
    for lang, formats in automatic.items():
        name = _track_name(formats)
        is_orig_key = lang.endswith("-orig")
        same_lang = original_auto is not None and base_language(lang) == original_auto
        # Without any hint about the spoken language every "-orig" track (or every
        # track, when there is none) is kept as "unknown"; otherwise tracks in
        # other languages are translations or dubbed-audio ASR.
        if original_auto is None:
            if orig_keys and not is_orig_key:
                continue
        elif len(automatic) > 1 and not same_lang:
            continue
        tracks.append(
            CaptionTrack(
                language=lang,
                kind="auto",
                formats=_formats(formats),
                name=name,
                is_original_language=True if same_lang else None,
                translated=False,
            )
        )
    return tracks


def translated_auto_languages(info: Mapping[str, Any]) -> list[str]:
    listed = {t.language for t in caption_tracks(info) if t.kind == "auto"}
    return sorted(set((info.get("automatic_captions") or {}).keys()) - listed)


def _formats(formats: Iterable[Mapping[str, Any]]) -> list[str]:
    seen: list[str] = []
    for entry in formats or []:
        ext = _clean_str(entry.get("ext"))
        if ext and ext not in seen:
            seen.append(ext)
    return seen


def _track_name(formats: Iterable[Mapping[str, Any]]) -> str | None:
    for entry in formats or []:
        name = _clean_str(entry.get("name"))
        if name:
            return name
    return None


def select_caption_track(
    tracks: list[CaptionTrack],
    *,
    original_language: str | None,
    preferred_languages: Iterable[str],
) -> CaptionTrack | None:
    """Pick the most faithful usable track.

    Order: manual track in the spoken language, automatic track in the spoken
    language, then (when the spoken language is unknown) manual tracks in the
    preferred languages, then any non-translated automatic track.
    """
    usable = [t for t in tracks if not t.translated and _usable_format(t) is not None]
    if not usable:
        return None
    original = base_language(original_language)
    preferred = [base_language(lang) for lang in preferred_languages if lang]

    def pick(candidates: list[CaptionTrack]) -> CaptionTrack | None:
        if not candidates:
            return None
        # Prefer exact "-orig" keys and shorter codes (es over es-419).
        return sorted(
            candidates, key=lambda t: (not t.language.endswith("-orig"), len(t.language))
        )[0]

    if original:
        manual = [t for t in usable if t.kind == "manual" and base_language(t.language) == original]
        if found := pick(manual):
            return found
        auto = [t for t in usable if t.kind == "auto" and t.is_original_language]
        if found := pick(auto):
            return found
        return None

    for lang in preferred:
        manual = [t for t in usable if t.kind == "manual" and base_language(t.language) == lang]
        if found := pick(manual):
            return found
    manual_any = [t for t in usable if t.kind == "manual"]
    if len(manual_any) == 1:
        return manual_any[0]
    auto = [t for t in usable if t.kind == "auto"]
    for lang in preferred:
        if found := pick([t for t in auto if base_language(t.language) == lang]):
            return found
    return pick(auto)


def _usable_format(track: CaptionTrack) -> str | None:
    for fmt in CAPTION_FORMAT_PREFERENCE:
        if fmt in track.formats:
            return fmt
    return None


def preferred_format(track: CaptionTrack) -> str:
    return _usable_format(track) or "vtt"


def normalize_metadata(info: Mapping[str, Any], ref: VideoRef) -> VideoMetadata:
    duration = info.get("duration")
    chapters = [
        Chapter(
            title=str(ch.get("title") or "").strip() or "Chapter",
            start_seconds=float(ch.get("start_time") or 0),
            end_seconds=float(ch["end_time"]) if ch.get("end_time") is not None else None,
        )
        for ch in (info.get("chapters") or [])
        if isinstance(ch, Mapping)
    ]
    description = _clean_str(info.get("description"))
    if description and len(description) > _DESCRIPTION_LIMIT:
        description = description[:_DESCRIPTION_LIMIT].rstrip() + " …"
    title = _clean_str(info.get("title")) or _clean_str(info.get("fulltitle")) or ref.video_id
    creator = (
        _clean_str(info.get("channel"))
        or _clean_str(info.get("uploader"))
        or _clean_str(info.get("creator"))
        or _clean_str(info.get("uploader_id"))
    )
    return VideoMetadata(
        platform=ref.platform,
        video_id=ref.video_id,
        canonical_url=ref.canonical_url,
        title=title,
        creator=creator,
        creator_url=_clean_str(info.get("channel_url")) or _clean_str(info.get("uploader_url")),
        duration_seconds=round(float(duration)) if isinstance(duration, int | float) else None,
        published_at=_format_date(info.get("upload_date"))
        or _format_date(info.get("release_date")),
        language=_clean_str(info.get("language")),
        availability=_clean_str(info.get("availability")),
        live_status=_clean_str(info.get("live_status")),
        description=description,
        tags=[str(t) for t in (info.get("tags") or [])][:30],
        chapters=chapters,
        thumbnail_url=_clean_str(info.get("thumbnail")),
        caption_tracks=caption_tracks(info),
    )
