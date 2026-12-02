"""Gemini and whisper.cpp adapters against simulated APIs/binaries."""

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from video_knowledge_mcp.errors import ErrorCode, VideoKnowledgeError
from video_knowledge_mcp.models import VideoMetadata, VideoRef
from video_knowledge_mcp.settings import Settings
from video_knowledge_mcp.transcription.base import MediaAsset
from video_knowledge_mcp.transcription.factory import plan_providers
from video_knowledge_mcp.transcription.gemini import (
    GeminiTranscriptionProvider,
    parse_gemini_transcript,
)
from video_knowledge_mcp.transcription.whisper_cpp import WhisperCppProvider
from video_knowledge_mcp.video.media import AudioChunk

from ..fakes import make_fake_binary

REF = VideoRef(platform="x", video_id="1", canonical_url="https://x.com/i/status/1")


def _asset(tmp_path: Path, duration: int = 60, platform: str = "x") -> MediaAsset:
    ref = (
        REF
        if platform == "x"
        else VideoRef(
            platform="youtube",
            video_id="dQw4w9WgXcQ",
            canonical_url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        )
    )
    metadata = VideoMetadata(
        platform=ref.platform,
        video_id=ref.video_id,
        canonical_url=ref.canonical_url,
        title="t",
        duration_seconds=duration,
        availability="public",
    )
    audio = tmp_path / "audio.webm"
    audio.write_bytes(b"audio")

    async def loader() -> Path:
        return audio

    return MediaAsset(ref=ref, metadata=metadata, work_dir=tmp_path / "work", _audio_loader=loader)


class FakeMedia:
    def __init__(self, chunks: list[tuple[float, float]]) -> None:
        self._chunks = chunks
        self.converted: list[tuple[float | None, float | None]] = []

    async def chunks(self, source: Path, work_dir: Path, *, chunk_seconds: int, fmt: str):
        work_dir.mkdir(parents=True, exist_ok=True)
        result = []
        for i, (offset, length) in enumerate(self._chunks):
            path = work_dir / f"chunk-{i}.{fmt}"
            path.write_bytes(b"x")
            result.append(AudioChunk(path, offset, length))
        return result

    async def convert(self, source: Path, target: Path, *, fmt: str, start=None, duration=None):
        self.converted.append((start, duration))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"x")
        return target


class APIError(Exception):
    def __init__(self, code: int) -> None:
        super().__init__(f"api error {code}")
        self.code = code


class FakeGemini:
    """Mimics the subset of google-genai's async client the provider uses."""

    def __init__(self, responses: list[Any]) -> None:
        self.responses = list(responses)
        self.uploaded: list[str] = []
        self.deleted: list[str] = []
        self.prompts: list[list[Any]] = []
        self.closed = False
        files = SimpleNamespace(upload=self._upload, get=self._get, delete=self._delete)
        models = SimpleNamespace(generate_content=self._generate)
        self.aio = SimpleNamespace(files=files, models=models, aclose=self._close)

    async def _upload(self, *, file: str, config: dict) -> Any:
        self.uploaded.append(file)
        return SimpleNamespace(name=f"files/{len(self.uploaded)}", state="PROCESSING")

    async def _get(self, *, name: str) -> Any:
        return SimpleNamespace(name=name, state="ACTIVE")

    async def _delete(self, *, name: str) -> None:
        self.deleted.append(name)

    async def _close(self) -> None:
        self.closed = True

    async def _generate(self, *, model: str, contents: list[Any], config: dict) -> Any:
        self.prompts.append(contents)
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        finish, payload = item
        return SimpleNamespace(
            text=json.dumps(payload),
            candidates=[SimpleNamespace(finish_reason=SimpleNamespace(name=finish))],
        )


def _gemini(settings: Settings, fake: FakeGemini, media: FakeMedia, key: bool = True):
    if key:
        settings._secrets["GEMINI_API_KEY"] = "test-key-123456"
    settings.providers.gemini.max_retries = 2
    return GeminiTranscriptionProvider(settings, media, client_factory=lambda _k: fake)  # type: ignore[arg-type]


def _payload(*segments: tuple[float, float, str]) -> dict:
    return {
        "language": "en",
        "segments": [{"start": s, "end": e, "text": t} for s, e, t in segments],
    }


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    async def instant(_seconds: float) -> None:
        return None

    monkeypatch.setattr("video_knowledge_mcp.transcription.gemini.asyncio.sleep", instant)


def test_parse_gemini_transcript_validates_and_offsets() -> None:
    raw = json.dumps(
        {
            "language": "ES",
            "segments": [
                {"start": "01:05", "end": "01:07", "text": " Hola  mundo ", "speaker": "Speaker 1"},
                {"start": 2, "end": 1, "text": "end before start"},
                {"start": 500, "end": 501, "text": "beyond clip"},
                {"start": 3, "text": ""},
            ],
        }
    )
    segments, language = parse_gemini_transcript(raw, offset=900, clip_length=120)
    assert language == "es"
    assert [(s.start, s.text, s.end) for s in segments] == [
        (902.0, "end before start", None),
        (965.0, "Hola mundo", 967.0),
    ]
    assert segments[1].speaker == "Speaker 1"
    with pytest.raises(VideoKnowledgeError):
        parse_gemini_transcript("not json")


async def test_gemini_uploads_chunks_offsets_and_deletes(
    settings: Settings, tmp_path: Path
) -> None:
    fake = FakeGemini([("STOP", _payload((0, 2, "one"))), ("STOP", _payload((1, 3, "two")))])
    media = FakeMedia([(0, 900), (900, 300)])
    result = await _gemini(settings, fake, media).transcribe(_asset(tmp_path, 1200))
    assert [(s.start, s.text) for s in result.segments] == [(0, "one"), (901, "two")]
    assert result.method == "provider" and result.provider == "gemini"
    assert result.model == settings.providers.gemini.model
    assert fake.deleted == ["files/1", "files/2"]
    assert fake.closed


async def test_gemini_retries_transient_errors(settings: Settings, tmp_path: Path) -> None:
    fake = FakeGemini([APIError(503), ("STOP", _payload((0, 1, "ok")))])
    result = await _gemini(settings, fake, FakeMedia([(0, 60)])).transcribe(_asset(tmp_path))
    assert result.segments[0].text == "ok"


async def test_gemini_auth_error_is_not_retried_and_cleans_up(
    settings: Settings, tmp_path: Path
) -> None:
    fake = FakeGemini([APIError(403)])
    with pytest.raises(VideoKnowledgeError) as exc:
        await _gemini(settings, fake, FakeMedia([(0, 60)])).transcribe(_asset(tmp_path))
    assert exc.value.code == ErrorCode.PROVIDER_FAILED
    assert "test-key" not in exc.value.message
    assert fake.deleted == ["files/1"]


async def test_gemini_truncation_splits_chunk(settings: Settings, tmp_path: Path) -> None:
    fake = FakeGemini(
        [
            ("MAX_TOKENS", _payload((0, 1, "cut"))),
            ("STOP", _payload((0, 1, "first half"))),
            ("STOP", _payload((0, 1, "second half"))),
        ]
    )
    media = FakeMedia([(0, 600)])
    result = await _gemini(settings, fake, media).transcribe(_asset(tmp_path, 600))
    assert [(s.start, s.text) for s in result.segments] == [(0, "first half"), (300, "second half")]
    assert media.converted == [(0.0, 300.0), (300.0, 300.0)]
    assert len(fake.deleted) == 3


async def test_gemini_youtube_url_mode(settings: Settings, tmp_path: Path) -> None:
    settings.providers.gemini.youtube_url_input = True
    fake = FakeGemini([("STOP", _payload((0, 1, "from url")))])
    result = await _gemini(settings, fake, FakeMedia([])).transcribe(
        _asset(tmp_path, 120, "youtube")
    )
    assert result.segments[0].text == "from url"
    assert fake.uploaded == []
    part = fake.prompts[0][0]
    assert part.file_data.file_uri == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"


async def test_gemini_without_key_is_unavailable(settings: Settings, tmp_path: Path) -> None:
    provider = _gemini(settings, FakeGemini([]), FakeMedia([]), key=False)
    assert not provider.status().available
    with pytest.raises(VideoKnowledgeError) as exc:
        await provider.transcribe(_asset(tmp_path))
    assert exc.value.code == ErrorCode.PROVIDER_UNAVAILABLE


WHISPER_SCRIPT = """
import json, sys, pathlib
argv = sys.argv[1:]
out = argv[argv.index("-of") + 1]
pathlib.Path(out + ".json").write_text(json.dumps({
    "result": {"language": "es"},
    "transcription": [
        {"offsets": {"from": 0, "to": 2500}, "text": " Hola a todos."},
        {"offsets": {"from": 2500, "to": 5000}, "text": "  "},
        {"offsets": {"from": 5000, "to": 9000}, "text": " Seguimos."},
    ],
}))
pathlib.Path(out + ".argv").write_text(json.dumps(argv))
if "-ng" not in argv:
    sys.stderr.write("whisper_backend_init_gpu: using Vulkan0 backend\\n")
"""


def _whisper(settings: Settings, tmp_path: Path, backend: str = "auto") -> WhisperCppProvider:
    model = tmp_path / "ggml-test.bin"
    model.write_bytes(b"m")
    cfg = settings.providers.whisper_cpp
    cfg.enabled = True
    cfg.binary = str(make_fake_binary(tmp_path / "bin", "whisper-cli", WHISPER_SCRIPT))
    cfg.model = model
    cfg.backend = backend  # type: ignore[assignment]
    return WhisperCppProvider(settings, FakeMedia([]))  # type: ignore[arg-type]


async def test_whisper_parses_output_and_reports_backend(
    settings: Settings, tmp_path: Path
) -> None:
    result = await _whisper(settings, tmp_path).transcribe(_asset(tmp_path))
    assert [(s.start, s.end, s.text) for s in result.segments] == [
        (0, 2.5, "Hola a todos."),
        (5, 9, "Seguimos."),
    ]
    assert result.language == "es"
    assert result.method == "local"
    assert "backend: Vulkan" in result.notes[0]


async def test_whisper_cpu_backend_disables_gpu(settings: Settings, tmp_path: Path) -> None:
    result = await _whisper(settings, tmp_path, "cpu").transcribe(_asset(tmp_path))
    argv = json.loads((tmp_path / "work" / "whisper-output.argv").read_text())
    assert "-ng" in argv
    assert "backend: CPU" in result.notes[0]


async def test_whisper_vulkan_required_but_unused(settings: Settings, tmp_path: Path) -> None:
    provider = _whisper(settings, tmp_path, "vulkan")
    script = Path(settings.providers.whisper_cpp.binary)
    script.write_text(script.read_text().replace("Vulkan0", "CPU"))
    with pytest.raises(VideoKnowledgeError) as exc:
        await provider.transcribe(_asset(tmp_path))
    assert exc.value.code == ErrorCode.PROVIDER_FAILED


def test_whisper_status_reports_missing_parts(settings: Settings) -> None:
    provider = WhisperCppProvider(settings, FakeMedia([]))  # type: ignore[arg-type]
    assert not provider.status().available  # disabled by default
    settings.providers.whisper_cpp.enabled = True
    settings.providers.whisper_cpp.binary = "/nonexistent/whisper-cli"
    assert "binary not found" in provider.status().detail


@pytest.mark.parametrize(
    ("strategy", "expected"),
    [
        ("auto", ["captions", "gemini", "whisper_cpp"]),
        ("captions", ["captions"]),
        ("provider", ["gemini", "whisper_cpp"]),
        ("local", ["whisper_cpp"]),
    ],
)
def test_strategy_plans(settings: Settings, strategy: str, expected: list[str]) -> None:
    assert plan_providers(settings, strategy) == expected  # type: ignore[arg-type]


def test_plan_respects_flags(settings: Settings) -> None:
    settings.transcription.fallback_to_local = False
    settings.transcription.prefer_captions = False
    assert plan_providers(settings, "auto") == ["gemini"]
    settings.transcription.provider = "whisper_cpp"
    assert plan_providers(settings, "provider") == ["whisper_cpp"]
