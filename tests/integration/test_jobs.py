"""Job pipeline with fixtures and simulated providers (no network)."""

import asyncio
import os
import shutil
import sqlite3
import time
from pathlib import Path

import pytest
from mcp.client import Client

from video_knowledge_mcp.container import AppContainer
from video_knowledge_mcp.errors import ErrorCode, Stage, VideoKnowledgeError
from video_knowledge_mcp.jobs.repository import JobRecord, Repository, now_iso
from video_knowledge_mcp.models import JobStatus, TranscriptResult, TranscriptSegment
from video_knowledge_mcp.server import build_server
from video_knowledge_mcp.settings import Settings
from video_knowledge_mcp.transcription.base import MediaAsset, ProviderStatus
from video_knowledge_mcp.transcription.captions import CaptionsProvider
from video_knowledge_mcp.transcription.factory import ProviderRegistry

from ..conftest import load_fixture_json
from ..fakes import fake_ytdlp

YT = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
VTT = (
    "WEBVTT\n\n00:00:01.000 --> 00:00:04.000\nThe original captions say this.\n\n"
    "00:00:04.000 --> 00:00:08.000\nAnd then something else.\n"
)


class FakeProvider:
    method = "provider"
    uploads_audio = True

    def __init__(
        self,
        name: str,
        *,
        error: VideoKnowledgeError | None = None,
        segments: int = 3,
        use_audio: bool = False,
        available: bool = True,
    ) -> None:
        self.name = name
        self.error = error
        self.segments = segments
        self.use_audio = use_audio
        self.available = available
        self.calls = 0
        self.after_audio = None  # optional callback, runs once the audio is downloaded

    def status(self) -> ProviderStatus:
        return ProviderStatus(self.name, self.available, "fake")

    async def transcribe(
        self, media: MediaAsset, language=None, include_timestamps=True, include_speakers=True
    ) -> TranscriptResult:
        self.calls += 1
        if self.use_audio:
            await media.local_audio()
            if self.after_audio:
                self.after_audio()
        if self.error:
            raise self.error
        return TranscriptResult(
            segments=[
                TranscriptSegment(
                    start=i * 5.0,
                    end=i * 5.0 + 5,
                    text=f"Segment number {i} of the fake transcript.",
                    speaker="Speaker 1",
                )
                for i in range(self.segments)
            ],
            language="en",
            method="provider",
            provider=self.name,
            model="fake-model",
        )


def _container(
    settings: Settings,
    tmp_path: Path,
    info: dict,
    *,
    captions: bool = True,
    gemini: FakeProvider | None = None,
    whisper: FakeProvider | None = None,
    audio_bytes: bytes | None = None,
) -> AppContainer:
    settings.extractor.binary = str(
        fake_ytdlp(
            tmp_path / "bin",
            info,
            captions={"vtt": VTT} if captions else {},
            audio_bytes=audio_bytes,
        )
    )
    probe = AppContainer(settings)
    registry = ProviderRegistry(
        captions=CaptionsProvider(settings, probe.extractor),
        providers={
            "gemini": gemini or FakeProvider("gemini"),
            "whisper_cpp": whisper or FakeProvider("whisper_cpp"),
        },
    )
    probe.repository.close()
    return AppContainer(settings, registry=registry)


async def _finish(app: AppContainer, job_id: str) -> JobRecord:
    for _ in range(100):
        record = await app.jobs.wait(job_id, 5)
        if record.status.is_terminal or record.status.has_transcript:
            return record
    raise AssertionError("job did not finish")


async def test_captions_path(settings: Settings, tmp_path: Path) -> None:
    app = _container(settings, tmp_path, load_fixture_json("ytdlp_youtube.json"))
    await app.startup()
    record, reused = await app.jobs.start(YT)
    assert not reused
    record = await _finish(app, record.job_id)
    assert record.status == JobStatus.TRANSCRIPT_READY
    _, transcript, _ = app.jobs.transcript_for(record.job_id, None)
    assert transcript.method == "captions"
    assert transcript.captions_kind == "manual"
    assert transcript.segments[0].text == "The original captions say this."
    assert not (app.jobs.jobs_dir / record.job_id).exists()
    assert app.registry.providers["gemini"].calls == 0
    await app.shutdown()


async def test_falls_back_when_no_captions(settings: Settings, tmp_path: Path) -> None:
    info = load_fixture_json("ytdlp_youtube.json") | {"subtitles": {}, "automatic_captions": {}}
    gemini = FakeProvider(
        "gemini",
        error=VideoKnowledgeError(ErrorCode.PROVIDER_FAILED, "quota", stage=Stage.PROVIDER),
    )
    app = _container(settings, tmp_path, info, gemini=gemini)
    await app.startup()
    record, _ = await app.jobs.start(YT)
    record = await _finish(app, record.job_id)
    assert record.status == JobStatus.TRANSCRIPT_READY
    assert record.provider == "whisper_cpp"
    assert [a["provider"] for a in record.attempts] == ["captions", "gemini", "whisper_cpp"]
    assert record.attempts[0]["code"] == "no_captions"
    await app.shutdown()


async def test_all_methods_fail_without_fake_article(settings: Settings, tmp_path: Path) -> None:
    info = load_fixture_json("ytdlp_youtube.json") | {"subtitles": {}, "automatic_captions": {}}
    app = _container(
        settings,
        tmp_path,
        info,
        gemini=FakeProvider("gemini", available=False),
        whisper=FakeProvider(
            "whisper_cpp",
            error=VideoKnowledgeError(
                ErrorCode.PROVIDER_FAILED, "crash", stage=Stage.TRANSCRIPTION
            ),
        ),
    )
    await app.startup()
    record, _ = await app.jobs.start(YT)
    record = await _finish(app, record.job_id)
    assert record.status == JobStatus.FAILED
    assert record.error["code"] == "transcription_failed"
    assert record.error["stage"] == "transcription"
    assert app.repository.get_transcript(record.job_id) is None
    with pytest.raises(VideoKnowledgeError) as exc:
        app.jobs.transcript_for(record.job_id, None)
    assert exc.value.code == ErrorCode.JOB_NOT_READY
    await app.shutdown()


async def test_fatal_error_stops_plan(settings: Settings, tmp_path: Path) -> None:
    info = load_fixture_json("ytdlp_youtube.json") | {"subtitles": {}, "automatic_captions": {}}
    whisper = FakeProvider("whisper_cpp")
    gemini = FakeProvider(
        "gemini",
        error=VideoKnowledgeError(ErrorCode.VIDEO_UNAVAILABLE, "private", stage=Stage.ACCESS),
    )
    app = _container(settings, tmp_path, info, gemini=gemini, whisper=whisper)
    await app.startup()
    record, _ = await app.jobs.start(YT)
    record = await _finish(app, record.job_id)
    assert record.status == JobStatus.FAILED
    assert record.error["code"] == "video_unavailable"
    assert whisper.calls == 0
    await app.shutdown()


async def test_idempotent_reuse_and_force(settings: Settings, tmp_path: Path) -> None:
    app = _container(settings, tmp_path, load_fixture_json("ytdlp_youtube.json"))
    await app.startup()
    first, _ = await app.jobs.start(YT)
    await _finish(app, first.job_id)
    again, reused = await app.jobs.start("https://youtu.be/dQw4w9WgXcQ")
    assert reused and again.job_id == first.job_id
    forced, reused = await app.jobs.start(YT, force=True)
    assert not reused and forced.job_id != first.job_id
    assert forced.idempotency_key != first.idempotency_key
    await _finish(app, forced.job_id)
    await app.shutdown()


async def test_restart_marks_running_jobs_interrupted(settings: Settings) -> None:
    repo = Repository(settings.storage.state_db)
    timestamp = now_iso()
    for job_id, status in (
        ("running1", JobStatus.TRANSCRIBING),
        ("ready1", JobStatus.TRANSCRIPT_READY),
    ):
        repo.create_job(
            JobRecord(
                job_id=job_id,
                idempotency_key="k",
                platform="youtube",
                video_id="v",
                canonical_url=YT,
                status=status,
                created_at=timestamp,
                updated_at=timestamp,
            )
        )
    repo.close()
    app = AppContainer(settings)
    await app.startup()
    assert app.jobs.get("running1").status == JobStatus.FAILED
    assert app.jobs.get("running1").error["code"] == "interrupted"
    assert app.jobs.get("ready1").status == JobStatus.TRANSCRIPT_READY
    await app.shutdown()


def test_temp_cleanup_respects_retention(settings: Settings) -> None:
    app = AppContainer(settings)
    old = app.jobs.jobs_dir / "old"
    new = app.jobs.jobs_dir / "new"
    for path in (old, new):
        path.mkdir(parents=True)
        (path / "audio.webm").write_bytes(b"x")
    past = time.time() - 3 * 86400
    os.utime(old, (past, past))
    settings.storage.keep_audio_days = 2
    assert app.jobs.cleanup_temp() == 1
    assert not old.exists() and new.exists()
    settings.storage.keep_audio_days = 0
    assert app.jobs.cleanup_temp() == 1
    app.repository.close()


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg required")
async def test_audio_download_is_probed_and_removed(settings: Settings, tmp_path: Path) -> None:
    wav = tmp_path / "tone.m4a"
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:duration=2",
        "-c:a",
        "aac",
        str(wav),
    )
    await proc.wait()
    info = load_fixture_json("ytdlp_youtube.json") | {"subtitles": {}, "automatic_captions": {}}
    app = _container(
        settings,
        tmp_path,
        info,
        captions=False,
        audio_bytes=wav.read_bytes(),
        gemini=FakeProvider("gemini", use_audio=True),
    )
    seen: list[tuple[str, str]] = []
    app.registry.get("gemini").after_audio = lambda: seen.append(
        sqlite3.connect(settings.storage.state_db)
        .execute("SELECT status, stage_message FROM jobs")
        .fetchone()
    )
    await app.startup()
    record, _ = await app.jobs.start(YT)
    record = await _finish(app, record.job_id)
    assert record.status == JobStatus.TRANSCRIPT_READY
    # While the provider works on the downloaded audio the job says so, not "downloading".
    assert seen == [("transcribing", "Transcribing with gemini")]
    assert record.media["codec"] == "aac"
    assert 1.5 < record.media["duration_seconds"] < 2.5
    assert not Path(record.media["temp_path"]).exists()
    await app.shutdown()


async def test_mcp_transcript_tools_paginate(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    info = load_fixture_json("ytdlp_youtube.json") | {"subtitles": {}, "automatic_captions": {}}
    app = _container(settings, tmp_path, info, gemini=FakeProvider("gemini", segments=2400))
    monkeypatch.setattr("video_knowledge_mcp.server.AppContainer", lambda _s: app)
    async with Client(build_server(settings)) as client:
        started = (await client.call_tool("start_transcription", {"url": YT})).structured_content
        job_id = started["job_id"]
        status = started
        while status["status"] not in ("transcript_ready", "failed"):
            status = (
                await client.call_tool("get_job_status", {"job_id": job_id, "wait_seconds": 5})
            ).structured_content
        assert status["status"] == "transcript_ready"
        assert status["source_id"] == "youtube:dQw4w9WgXcQ"
        assert status["transcript"]["method"] == "provider"
        profile = status["writing_profile"]
        assert profile["recommended_tier"] in ("standard", "deep")
        assert profile["speakers"] >= 1
        assert profile["characters"] == status["transcript"]["characters"]
        page = (
            await client.call_tool("get_transcript", {"source_id": "youtube:dQw4w9WgXcQ"})
        ).structured_content
        assert page["complete"] is False
        assert page["next_offset"] == page["returned_blocks"]
        assert page["text"].startswith("[00:00] Speaker 1: Segment number 0")
        chunk = (
            await client.call_tool(
                "get_transcript_chunk",
                {"job_id": job_id, "offset": page["next_offset"], "limit": 10},
            )
        ).structured_content
        assert chunk["returned_blocks"] == 10 and chunk["offset"] == page["next_offset"]
        bad = await client.call_tool("get_transcript_chunk", {"job_id": job_id, "offset": 999999})
        assert bad.is_error
        missing = await client.call_tool("get_job_status", {"job_id": "nope"})
        assert missing.is_error and "job_not_found" in missing.content[0].text
