"""Writing tier recommendation (standard | deep) from transcript metrics."""

from video_knowledge_mcp.writing import writing_profile


def test_short_single_speaker_video_is_standard() -> None:
    profile = writing_profile(characters=18_716, duration_seconds=963, speakers=0)
    assert profile.recommended_tier == "standard"
    assert profile.reasons == ["short single-speaker transcript (18716 characters, 16 min)"]


def test_long_transcript_is_deep() -> None:
    profile = writing_profile(characters=30_000, duration_seconds=1200, speakers=1)
    assert profile.recommended_tier == "deep"
    assert profile.reasons == ["long transcript (30000 characters)"]


def test_long_video_is_deep() -> None:
    profile = writing_profile(characters=10_000, duration_seconds=2700, speakers=None)
    assert profile.recommended_tier == "deep"
    assert profile.reasons == ["long video (45 min)"]


def test_several_speakers_is_deep() -> None:
    profile = writing_profile(characters=5_000, duration_seconds=None, speakers=2)
    assert profile.recommended_tier == "deep"
    assert profile.reasons == ["2 speakers: positions must be attributed"]
    assert profile.speakers == 2 and profile.duration_seconds is None
