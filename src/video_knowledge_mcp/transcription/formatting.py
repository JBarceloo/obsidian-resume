"""Readable transcript views: timestamped blocks, pagination and Markdown."""

from __future__ import annotations

from dataclasses import dataclass

from ..models import TranscriptSegment
from .caption_formats import format_timestamp


@dataclass(frozen=True)
class TranscriptBlock:
    index: int
    start: float
    end: float | None
    speaker: str | None
    text: str

    def render(self) -> str:
        stamp = format_timestamp(self.start, always_hours=self.start >= 3600)
        speaker = f"{self.speaker}: " if self.speaker else ""
        return f"[{stamp}] {speaker}{self.text}"


def build_blocks(
    segments: list[TranscriptSegment], *, max_seconds: float = 30.0, max_chars: int = 600
) -> list[TranscriptBlock]:
    """Merge consecutive segments into paragraph-sized blocks.

    Text is concatenated verbatim; a block never mixes speakers and starts at the
    timestamp of its first segment, so every block stays traceable to the source.
    """
    blocks: list[TranscriptBlock] = []
    current: list[TranscriptSegment] = []

    def flush() -> None:
        if not current:
            return
        blocks.append(
            TranscriptBlock(
                index=len(blocks),
                start=current[0].start,
                end=current[-1].end,
                speaker=current[0].speaker,
                text=" ".join(s.text for s in current),
            )
        )
        current.clear()

    for segment in segments:
        if current:
            same_speaker = segment.speaker == current[0].speaker
            too_long = segment.start - current[0].start >= max_seconds
            too_big = sum(len(s.text) for s in current) + len(segment.text) > max_chars
            if not same_speaker or too_long or too_big:
                flush()
        current.append(segment)
    flush()
    return blocks


def render_blocks(blocks: list[TranscriptBlock]) -> str:
    return "\n\n".join(block.render() for block in blocks)
