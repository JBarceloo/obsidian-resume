"""ffmpeg/ffprobe adapter: probing, format conversion and chunking."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path

from ..errors import ErrorCode, Stage, VideoKnowledgeError
from ..procs import run_command
from ..settings import Settings


def _positive_float(value: object) -> float | None:
    """Parse an ffprobe number; ``"N/A"``, garbage, NaN/Inf and non-positive give ``None``."""
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def _positive_int(value: object) -> int | None:
    number = _positive_float(value)
    return int(number) if number is not None else None


@dataclass(frozen=True)
class MediaInfo:
    duration_seconds: float | None
    codec: str | None
    sample_rate: int | None
    channels: int | None
    size_bytes: int


@dataclass(frozen=True)
class AudioChunk:
    path: Path
    offset_seconds: float
    duration_seconds: float


class MediaProcessor:
    def __init__(self, settings: Settings) -> None:
        self._ffmpeg = settings.media.ffmpeg_binary
        self._ffprobe = settings.media.ffprobe_binary
        self._timeout = settings.app.job_timeout_seconds

    async def probe(self, path: Path) -> MediaInfo:
        argv = [
            self._ffprobe,
            "-v",
            "error",
            "-select_streams",
            "a:0",
            "-show_entries",
            "format=duration:stream=codec_name,sample_rate,channels",
            "-of",
            "json",
            str(path),
        ]
        result = await run_command(argv, timeout=60, stage=Stage.EXTRACTION)
        if result.returncode != 0:
            raise VideoKnowledgeError(
                ErrorCode.EXTRACTION_FAILED,
                "ffprobe could not read the downloaded media.",
                stage=Stage.EXTRACTION,
            )
        try:
            data = json.loads(result.stdout_text or "{}")
        except json.JSONDecodeError as exc:
            raise VideoKnowledgeError(
                ErrorCode.EXTRACTION_FAILED,
                "ffprobe returned invalid output for the downloaded media.",
                stage=Stage.EXTRACTION,
            ) from exc
        if not isinstance(data, dict):
            data = {}
        streams = data.get("streams")
        stream = streams[0] if isinstance(streams, list) and streams else None
        if not isinstance(stream, dict):
            stream = {}
            streams = None
        fmt = data.get("format")
        duration = fmt.get("duration") if isinstance(fmt, dict) else None
        if not streams:
            raise VideoKnowledgeError(
                ErrorCode.UNSUPPORTED_CONTENT,
                "The downloaded media has no audio track.",
                stage=Stage.EXTRACTION,
            )
        return MediaInfo(
            duration_seconds=_positive_float(duration),
            codec=str(stream["codec_name"]) if stream.get("codec_name") else None,
            sample_rate=_positive_int(stream.get("sample_rate")),
            channels=_positive_int(stream.get("channels")),
            size_bytes=path.stat().st_size,
        )

    async def convert(
        self,
        source: Path,
        target: Path,
        *,
        fmt: str,
        start: float | None = None,
        duration: float | None = None,
    ) -> Path:
        """Convert to mono 16 kHz ``wav`` (PCM) or ``ogg`` (Opus 32 kbps)."""
        codec_args = {
            "wav": ["-c:a", "pcm_s16le"],
            "ogg": ["-c:a", "libopus", "-b:a", "32k", "-application", "voip"],
        }
        if fmt not in codec_args:
            raise ValueError(f"unsupported target format {fmt}")
        argv = [self._ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y"]
        if start is not None:
            argv += ["-ss", f"{start:.3f}"]
        argv += ["-i", str(source)]
        if duration is not None:
            argv += ["-t", f"{duration:.3f}"]
        argv += ["-vn", "-ac", "1", "-ar", "16000", *codec_args[fmt], str(target)]
        result = await run_command(argv, timeout=self._timeout, stage=Stage.EXTRACTION)
        if result.returncode != 0 or not target.is_file():
            raise VideoKnowledgeError(
                ErrorCode.EXTRACTION_FAILED,
                f"ffmpeg could not convert the audio: {result.stderr_tail(2)[:200]}",
                stage=Stage.EXTRACTION,
            )
        return target

    async def chunks(
        self, source: Path, work_dir: Path, *, chunk_seconds: int, fmt: str
    ) -> list[AudioChunk]:
        """Split ``source`` into consecutive chunks of at most ``chunk_seconds``."""
        info = await self.probe(source)
        total = info.duration_seconds or 0
        work_dir.mkdir(parents=True, exist_ok=True)
        if not total:
            # The container reports no duration (common with streamed webm): convert the whole
            # file first and measure the converted audio, so the split below still works.
            full = await self.convert(source, work_dir / f"full.{fmt}", fmt=fmt)
            total = (await self.probe(full)).duration_seconds or 0
            if total <= chunk_seconds:
                return [AudioChunk(full, 0.0, float(total))]
            source = full
        if total <= chunk_seconds:
            target = await self.convert(source, work_dir / f"chunk-000.{fmt}", fmt=fmt)
            return [AudioChunk(target, 0.0, total)]
        result: list[AudioChunk] = []
        for index in range(math.ceil(total / chunk_seconds)):
            start = index * chunk_seconds
            length = min(chunk_seconds, total - start)
            if length < 0.5:
                break
            target = work_dir / f"chunk-{index:03d}.{fmt}"
            await self.convert(source, target, fmt=fmt, start=start, duration=length)
            result.append(AudioChunk(target, float(start), float(length)))
        return result
