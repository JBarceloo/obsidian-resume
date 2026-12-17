"""WhisperCppProvider: local transcription with whisper.cpp (`whisper-cli`).

Audio never leaves the machine. The binary decides the backend: a Vulkan build
uses the GPU unless ``backend = "cpu"`` passes ``--no-gpu``. The backend actually
used is read from whisper.cpp's own log and reported in the transcript notes.
"""

from __future__ import annotations

import json
import math
import os
import re
from pathlib import Path

from ..errors import ErrorCode, Stage, VideoKnowledgeError
from ..models import TranscriptResult, TranscriptSegment
from ..procs import run_command, which
from ..settings import Settings
from ..video.media import MediaProcessor
from ..video.metadata import base_language
from .base import MediaAsset, ProviderStatus

_GPU_BACKEND = re.compile(r"using (\w+) backend")


class WhisperCppProvider:
    name = "whisper_cpp"
    method = "local"
    uploads_audio = False

    def __init__(self, settings: Settings, media: MediaProcessor) -> None:
        self._cfg = settings.providers.whisper_cpp
        self._media = media

    def status(self) -> ProviderStatus:
        if not self._cfg.enabled:
            return ProviderStatus(self.name, False, "disabled in config ([providers.whisper_cpp])")
        if which(self._cfg.binary) is None:
            return ProviderStatus(self.name, False, f"binary not found: {self._cfg.binary}")
        if self._cfg.model is None or not self._cfg.model.is_file():
            return ProviderStatus(self.name, False, f"model not found: {self._cfg.model}")
        return ProviderStatus(
            self.name, True, f"{self._cfg.model.name}, backend={self._cfg.backend}"
        )

    def _threads(self) -> int:
        return self._cfg.threads or min(8, os.cpu_count() or 4)

    async def transcribe(
        self,
        media: MediaAsset,
        language: str | None = None,
        include_timestamps: bool = True,
        include_speakers: bool = True,
    ) -> TranscriptResult:
        status = self.status()
        if not status.available:
            raise VideoKnowledgeError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                f"whisper.cpp is not available: {status.detail}",
                recovery="Configure [providers.whisper_cpp] (see README) and run doctor.",
                stage=Stage.PROVIDER,
            )
        source = await media.local_audio()
        wav = await self._media.convert(source, media.work_dir / "whisper-input.wav", fmt="wav")
        out_base = media.work_dir / "whisper-output"
        raw_lang = language or self._cfg.language or "auto"
        lang = "auto" if raw_lang == "auto" else (base_language(raw_lang) or raw_lang)
        argv = [
            self._cfg.binary,
            "-m",
            str(self._cfg.model),
            "-f",
            str(wav),
            "-l",
            lang,
            "-t",
            str(self._threads()),
            "-oj",
            "-of",
            str(out_base),
        ]
        if self._cfg.backend == "cpu":
            argv.append("-ng")
        result = await run_command(
            argv, timeout=self._cfg.timeout_seconds, stage=Stage.TRANSCRIPTION
        )
        output = Path(f"{out_base}.json")
        if result.returncode != 0 or not output.is_file():
            raise VideoKnowledgeError(
                ErrorCode.PROVIDER_FAILED,
                f"whisper-cli failed (exit {result.returncode}): {result.stderr_tail(2)[:240]}",
                recovery='Run whisper-cli manually on a short file; try backend = "cpu".',
                stage=Stage.TRANSCRIPTION,
                retryable=True,
            )
        backend = self._detect_backend(result.stderr_text)
        if self._cfg.backend == "vulkan" and backend != "Vulkan":
            raise VideoKnowledgeError(
                ErrorCode.PROVIDER_FAILED,
                f'backend = "vulkan" was requested but whisper.cpp used {backend}.',
                recovery='Use a Vulkan build of whisper.cpp or set backend = "auto".',
                stage=Stage.PROVIDER,
            )
        try:
            segments, detected = parse_whisper_json(
                output.read_text(encoding="utf-8", errors="replace")
            )
        except (json.JSONDecodeError, ValueError, KeyError, TypeError) as exc:
            raise VideoKnowledgeError(
                ErrorCode.PROVIDER_FAILED,
                f"whisper.cpp returned invalid JSON output: {exc}",
                stage=Stage.TRANSCRIPTION,
                retryable=True,
            ) from exc
        if not segments:
            raise VideoKnowledgeError(
                ErrorCode.TRANSCRIPTION_FAILED,
                "whisper.cpp produced an empty transcript (no speech detected?).",
                stage=Stage.TRANSCRIPTION,
            )
        return TranscriptResult(
            segments=segments,
            language=detected or (None if lang == "auto" else lang),
            method="local",
            provider=self.name,
            model=self._cfg.model.name if self._cfg.model else None,
            source_format="whisper-json",
            notes=[
                f"Local transcription (whisper.cpp, backend: {backend}). No speaker labels.",
            ],
        )

    @staticmethod
    def _detect_backend(stderr: str) -> str:
        match = _GPU_BACKEND.search(stderr)
        if match:
            return match.group(1).rstrip("0123456789") or match.group(1)
        return "CPU"


def parse_whisper_json(raw: str) -> tuple[list[TranscriptSegment], str | None]:
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("whisper JSON root must be an object")
    items = data.get("transcription")
    segments: list[TranscriptSegment] = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        text = " ".join(str(item.get("text", "")).split())
        if not text:
            continue
        offsets = item.get("offsets")
        if not isinstance(offsets, dict):
            offsets = {}
        try:
            start_raw = float(offsets.get("from", 0)) / 1000
        except (TypeError, ValueError):
            start_raw = 0.0
        start = max(0.0, start_raw) if math.isfinite(start_raw) else 0.0
        end: float | None = None
        if offsets.get("to") is not None:
            try:
                end_raw = float(offsets["to"]) / 1000
            except (TypeError, ValueError):
                end_raw = None
            if end_raw is not None and math.isfinite(end_raw):
                end = max(start, end_raw)
        segments.append(TranscriptSegment(start=start, end=end, text=text))
    result_block = data.get("result")
    language = result_block.get("language") if isinstance(result_block, dict) else None
    return segments, language if isinstance(language, str) else None
