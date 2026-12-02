import json

import pytest

from video_knowledge_mcp.models import TranscriptSegment
from video_knowledge_mcp.transcription.caption_formats import (
    format_timestamp,
    parse_caption_file,
    parse_timestamp,
)
from video_knowledge_mcp.transcription.formatting import build_blocks, render_blocks

# Structure mirrors real YouTube automatic VTT: a single-space line inside cues,
# word timing tags, 10 ms transition cues and rolling repetition of the last line.
ROLLING_VTT = "\n".join(
    [
        "WEBVTT",
        "Kind: captions",
        "Language: en",
        "",
        "00:00:00.320 --> 00:00:04.790 align:start position:0%",
        " ",
        "[Music]",
        "",
        "00:00:04.790 --> 00:00:04.800 align:start position:0%",
        " ",
        " ",
        "",
        "00:00:04.800 --> 00:00:07.790 align:start position:0%",
        " ",
        "Agents<00:00:05.039><c> need</c><00:00:05.359><c> durable</c>",
        "",
        "00:00:07.790 --> 00:00:07.800 align:start position:0%",
        "Agents need durable",
        " ",
        "",
        "00:00:07.800 --> 00:00:11.950 align:start position:0%",
        "Agents need durable",
        "memory &amp; context.<00:00:08.800><c> That</c><00:00:09.039><c> is</c>",
        "",
        "00:00:11.950 --> 00:00:11.960 align:start position:0%",
        "memory &amp; context. That is",
        " ",
        "",
        "00:00:11.960 --> 00:00:14.000 align:start position:0%",
        "memory &amp; context. That is",
        "the thesis.",
        "",
    ]
)

SRT = """1
00:00:01,360 --> 00:00:03,040
First line
continues here

2
00:01:02,500 --> 00:01:05,000
<i>Second</i> cue
"""


def test_timestamps_roundtrip() -> None:
    assert parse_timestamp("00:01:02.500") == 62.5
    assert parse_timestamp("01:02,5") == 62.5
    assert parse_timestamp("1:00:00.000") == 3600
    assert format_timestamp(62.9) == "01:02"
    assert format_timestamp(3725) == "01:02:05"
    assert format_timestamp(5, always_hours=True) == "00:00:05"
    with pytest.raises(ValueError):
        parse_timestamp("nonsense")


def test_rolling_vtt_is_deduplicated() -> None:
    segments = parse_caption_file(ROLLING_VTT, "vtt")
    assert [s.text for s in segments] == [
        "[Music]",
        "Agents need durable",
        "memory & context. That is",
        "the thesis.",
    ]
    assert segments[1].start == pytest.approx(4.8)


def test_srt_joins_lines_and_strips_tags() -> None:
    segments = parse_caption_file(SRT, "srt")
    assert segments[0].text == "First line continues here"
    assert segments[1].text == "Second cue"
    assert segments[1].start == pytest.approx(62.5)
    assert segments[1].end == pytest.approx(65.0)


def test_json3_events() -> None:
    raw = json.dumps(
        {
            "events": [
                {"tStartMs": 0, "dDurationMs": 50000},
                {
                    "tStartMs": 1000,
                    "dDurationMs": 2000,
                    "segs": [{"utf8": "Hola"}, {"utf8": " mundo"}],
                },
                {"tStartMs": 3000, "aAppend": 1, "segs": [{"utf8": "\n"}]},
                {"tStartMs": 3500, "dDurationMs": 1000, "segs": [{"utf8": "otra &amp; frase"}]},
                {"tStartMs": 4500, "dDurationMs": 1000, "segs": [{"utf8": "otra &amp; frase"}]},
            ]
        }
    )
    segments = parse_caption_file(raw, "json3")
    assert [(s.start, s.text) for s in segments] == [(1.0, "Hola mundo"), (3.5, "otra & frase")]
    assert segments[1].end == pytest.approx(5.5)


def test_unsupported_format() -> None:
    with pytest.raises(ValueError):
        parse_caption_file("x", "ttml")


def test_blocks_merge_but_never_mix_speakers() -> None:
    segments = [
        TranscriptSegment(start=0, end=2, text="Uno.", speaker="Speaker 1"),
        TranscriptSegment(start=2, end=4, text="Dos.", speaker="Speaker 1"),
        TranscriptSegment(start=4, end=6, text="Tres.", speaker="Speaker 2"),
        TranscriptSegment(start=40, end=42, text="Cuatro.", speaker="Speaker 2"),
    ]
    blocks = build_blocks(segments, max_seconds=30)
    assert [(b.start, b.speaker, b.text) for b in blocks] == [
        (0, "Speaker 1", "Uno. Dos."),
        (4, "Speaker 2", "Tres."),
        (40, "Speaker 2", "Cuatro."),
    ]
    assert render_blocks(blocks).splitlines()[0] == "[00:00] Speaker 1: Uno. Dos."
