from video_knowledge_mcp.models import CaptionTrack, VideoRef
from video_knowledge_mcp.video.metadata import (
    caption_tracks,
    normalize_metadata,
    select_caption_track,
    translated_auto_languages,
)

from ..conftest import load_fixture_json

REF = VideoRef(
    platform="youtube",
    video_id="dQw4w9WgXcQ",
    canonical_url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
)


def test_normalize_youtube_metadata() -> None:
    md = normalize_metadata(load_fixture_json("ytdlp_youtube.json"), REF)
    assert md.title.startswith("Rick Astley")
    assert md.creator == "Rick Astley"
    assert md.duration_seconds == 213
    assert md.published_at == "2009-10-25"
    assert md.language == "en"
    assert md.availability == "public"


def test_translated_auto_captions_are_hidden() -> None:
    info = load_fixture_json("ytdlp_youtube.json")
    tracks = caption_tracks(info)
    auto = sorted(t.language for t in tracks if t.kind == "auto")
    assert auto == ["en", "en-orig"]
    assert all(t.is_original_language for t in tracks if t.kind == "auto")
    assert translated_auto_languages(info) == ["de", "es", "fr"]


def test_manual_original_language_wins() -> None:
    md = normalize_metadata(load_fixture_json("ytdlp_youtube.json"), REF)
    track = select_caption_track(
        md.caption_tracks, original_language="en", preferred_languages=["es"]
    )
    assert track is not None
    assert (track.language, track.kind) == ("en", "manual")


def test_auto_original_beats_manual_translation() -> None:
    tracks = [
        CaptionTrack(language="es", kind="manual", formats=["vtt"], is_original_language=False),
        CaptionTrack(
            language="en-orig", kind="auto", formats=["json3", "vtt"], is_original_language=True
        ),
        CaptionTrack(language="en", kind="auto", formats=["json3"], is_original_language=True),
    ]
    track = select_caption_track(tracks, original_language="en", preferred_languages=["es"])
    assert track is not None
    assert (track.language, track.kind) == ("en-orig", "auto")


def test_unknown_language_uses_preferred_manual_then_auto() -> None:
    tracks = [
        CaptionTrack(language="de", kind="manual", formats=["vtt"]),
        CaptionTrack(language="en", kind="manual", formats=["srt"]),
        CaptionTrack(language="de", kind="auto", formats=["vtt"]),
    ]
    track = select_caption_track(tracks, original_language=None, preferred_languages=["es", "en"])
    assert track is not None
    assert track.language == "en"
    only_auto = [
        CaptionTrack(language="de", kind="auto", formats=["vtt"]),
        CaptionTrack(language="en", kind="auto", formats=["vtt"]),
    ]
    assert (
        select_caption_track(only_auto, original_language=None, preferred_languages=["en"]).language
        == "en"
    )


def test_no_usable_track() -> None:
    tracks = [CaptionTrack(language="en", kind="manual", formats=["ttml"])]
    assert select_caption_track(tracks, original_language="en", preferred_languages=[]) is None
    assert select_caption_track([], original_language=None, preferred_languages=["es"]) is None


def test_original_language_without_captions_returns_none() -> None:
    tracks = [
        CaptionTrack(language="fr", kind="manual", formats=["vtt"], is_original_language=False)
    ]
    assert select_caption_track(tracks, original_language="en", preferred_languages=["fr"]) is None


def test_x_metadata() -> None:
    ref = VideoRef(
        platform="x",
        video_id="1888888888888888888",
        canonical_url="https://x.com/exampledev/status/1888888888888888888",
    )
    md = normalize_metadata(load_fixture_json("ytdlp_x.json"), ref)
    assert md.creator == "Example Dev"
    assert md.duration_seconds == 95
    assert md.caption_tracks == []


def test_auto_dubbed_video_uses_declared_language_not_first_orig_track() -> None:
    from video_knowledge_mcp.video.metadata import caption_tracks, select_caption_track

    fmt = [{"ext": "vtt", "name": "x"}]
    info = {
        "language": "en-US",
        "automatic_captions": {
            "bn-orig": fmt,
            "bn": fmt,
            "en-orig": fmt,
            "en": fmt,
            "es-orig": fmt,
            "fr": fmt,
        },
    }
    tracks = caption_tracks(info)
    assert {t.language for t in tracks} == {"en-orig", "en"}
    selected = select_caption_track(tracks, original_language="en-US", preferred_languages=["es"])
    assert selected is not None and selected.language == "en-orig"
