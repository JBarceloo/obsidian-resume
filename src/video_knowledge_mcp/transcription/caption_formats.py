"""Parsers for YouTube json3, WebVTT and SRT caption files.

All parsers return :class:`TranscriptSegment` lists with timestamps in seconds.
Text is kept verbatim apart from markup removal and whitespace normalization;
the rolling duplication of YouTube automatic captions is collapsed.
"""

from __future__ import annotations

import html
import json
import re

from ..models import TranscriptSegment

_TIMESTAMP = re.compile(r"(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{1,3})")
_CUE_TIMING = re.compile(
    r"^\s*((?:\d+:)?\d{1,2}:\d{2}[.,]\d{1,3})\s*-->\s*((?:\d+:)?\d{1,2}:\d{2}[.,]\d{1,3})"
)
_TAG = re.compile(r"<[^>]+>")
_SPACES = re.compile(r"\s+")


def parse_timestamp(value: str) -> float:
    match = _TIMESTAMP.fullmatch(value.strip())
    if not match:
        raise ValueError(f"invalid timestamp: {value!r}")
    hours, minutes, seconds, fraction = match.groups()
    millis = int(fraction.ljust(3, "0"))
    return int(hours or 0) * 3600 + int(minutes) * 60 + int(seconds) + millis / 1000


def format_timestamp(seconds: float, *, always_hours: bool = False) -> str:
    total = max(0, int(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours or always_hours:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def _clean(text: str) -> str:
    text = _TAG.sub("", text)
    text = html.unescape(text).replace("​", "")
    return _SPACES.sub(" ", text).strip()


def parse_json3(raw: str) -> list[TranscriptSegment]:
    data = json.loads(raw)
    segments: list[TranscriptSegment] = []
    for event in data.get("events") or []:
        segs = event.get("segs")
        if not segs:
            continue
        text = _clean("".join(str(seg.get("utf8", "")) for seg in segs))
        if not text:
            continue
        start = float(event.get("tStartMs", 0)) / 1000
        duration = event.get("dDurationMs")
        end = start + float(duration) / 1000 if duration is not None else None
        segments.append(TranscriptSegment(start=start, end=end, text=text))
    return _dedupe(segments)


def _cue_blocks(raw: str) -> list[tuple[float, float, list[str]]]:
    blocks: list[tuple[float, float, list[str]]] = []
    lines = raw.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    index = 0
    while index < len(lines):
        match = _CUE_TIMING.match(lines[index])
        if not match:
            index += 1
            continue
        start, end = parse_timestamp(match.group(1)), parse_timestamp(match.group(2))
        index += 1
        text_lines: list[str] = []
        # A cue ends at an empty line. YouTube auto captions contain lines made
        # of a single space inside cues, so whitespace-only lines are content.
        while index < len(lines) and lines[index] != "" and not _CUE_TIMING.match(lines[index]):
            text_lines.append(lines[index])
            index += 1
        blocks.append((start, end, text_lines))
    return blocks


def parse_vtt(raw: str) -> list[TranscriptSegment]:
    segments: list[TranscriptSegment] = []
    previous_lines: list[str] = []
    for start, end, text_lines in _cue_blocks(raw):
        cleaned = [_clean(line) for line in text_lines]
        cleaned = [line for line in cleaned if line]
        if not cleaned or end - start < 0.05:
            # YouTube emits ~10 ms "transition" cues that repeat the last line.
            continue
        # Rolling captions repeat the previous cue's last line as their first line.
        if previous_lines and cleaned[0] == previous_lines[-1]:
            cleaned = cleaned[1:]
        if not cleaned:
            continue
        previous_lines = cleaned
        segments.append(TranscriptSegment(start=start, end=end, text=" ".join(cleaned)))
    return _dedupe(segments)


def parse_srt(raw: str) -> list[TranscriptSegment]:
    segments: list[TranscriptSegment] = []
    for start, end, text_lines in _cue_blocks(raw):
        text = _clean(" ".join(text_lines))
        if text:
            segments.append(TranscriptSegment(start=start, end=end, text=text))
    return _dedupe(segments)


def parse_caption_file(raw: str, fmt: str) -> list[TranscriptSegment]:
    fmt = fmt.lower().lstrip(".")
    if fmt == "json3":
        return parse_json3(raw)
    if fmt == "vtt":
        return parse_vtt(raw)
    if fmt == "srt":
        return parse_srt(raw)
    raise ValueError(f"unsupported caption format: {fmt}")


def _dedupe(segments: list[TranscriptSegment]) -> list[TranscriptSegment]:
    result: list[TranscriptSegment] = []
    for segment in sorted(segments, key=lambda s: s.start):
        if result and result[-1].text == segment.text:
            last = result[-1]
            result[-1] = last.model_copy(
                update={"end": max(last.end or 0, segment.end or 0) or None}
            )
            continue
        result.append(segment)
    return result
