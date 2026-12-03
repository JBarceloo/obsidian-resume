"""Writing tier recommendation for the agent that writes the article.

The server stays provider-independent: it recommends a tier (``standard`` or
``deep``) from transcript metrics, and the client maps the tier to one of its
models (the bundled skill maps them to Claude Sonnet and Opus).
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

WritingTier = Literal["standard", "deep"]

DEEP_MIN_CHARACTERS = 30_000
DEEP_MIN_DURATION_SECONDS = 2_700
DEEP_MIN_SPEAKERS = 2


class WritingProfile(BaseModel):
    recommended_tier: WritingTier = Field(
        description="standard: a fast model writes well; deep: use the most capable model."
    )
    reasons: list[str]
    characters: int
    duration_seconds: int | None = None
    speakers: int | None = Field(
        default=None, description="Distinct labelled speakers (0 or None: not labelled)."
    )


def writing_profile(
    *, characters: int, duration_seconds: float | None, speakers: int | None
) -> WritingProfile:
    duration = int(duration_seconds) if duration_seconds else None
    reasons: list[str] = []
    if characters >= DEEP_MIN_CHARACTERS:
        reasons.append(f"long transcript ({characters} characters)")
    if duration and duration >= DEEP_MIN_DURATION_SECONDS:
        reasons.append(f"long video ({duration // 60} min)")
    if speakers and speakers >= DEEP_MIN_SPEAKERS:
        reasons.append(f"{speakers} speakers: positions must be attributed")
    tier: WritingTier = "deep" if reasons else "standard"
    if not reasons:
        length = f"{characters} characters" + (f", {duration // 60} min" if duration else "")
        reasons.append(f"short single-speaker transcript ({length})")
    return WritingProfile(
        recommended_tier=tier,
        reasons=reasons,
        characters=characters,
        duration_seconds=duration,
        speakers=speakers,
    )
