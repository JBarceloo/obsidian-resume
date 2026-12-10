from pathlib import Path

import pytest

from video_knowledge_mcp.errors import ErrorCode, VideoKnowledgeError
from video_knowledge_mcp.settings import Settings
from video_knowledge_mcp.video.extractor import YtDlpExtractor
from video_knowledge_mcp.video.url_parser import parse_video_url

from ..conftest import load_fixture_json
from ..fakes import fake_ytdlp, read_argv_log

ALLOWED = ["youtube.com", "youtu.be", "x.com", "twitter.com"]


def _extractor(settings: Settings, binary: Path) -> YtDlpExtractor:
    settings.extractor.binary = str(binary)
    return YtDlpExtractor(settings)


async def test_metadata_uses_safe_argv(settings: Settings, tmp_path: Path) -> None:
    bindir = tmp_path / "bin"
    binary = fake_ytdlp(bindir, load_fixture_json("ytdlp_youtube.json"))
    ref = parse_video_url("https://youtu.be/dQw4w9WgXcQ", ALLOWED)
    md = await _extractor(settings, binary).fetch_metadata(ref)
    assert md.video_id == "dQw4w9WgXcQ"
    argv = read_argv_log(bindir)[0]
    assert "--ignore-config" in argv
    assert argv[argv.index("--use-extractors") + 1] == "youtube"
    assert argv[-2:] == ["--", "https://www.youtube.com/watch?v=dQw4w9WgXcQ"]
    assert "--cookies-from-browser" not in argv
    assert argv[argv.index("--js-runtimes") + 1] == "node"


async def test_cookies_only_when_configured(settings: Settings, tmp_path: Path) -> None:
    bindir = tmp_path / "bin"
    binary = fake_ytdlp(bindir, load_fixture_json("ytdlp_youtube.json"))
    settings.extractor.cookies_from_browser = "firefox"
    ref = parse_video_url("https://youtu.be/dQw4w9WgXcQ", ALLOWED)
    await _extractor(settings, binary).fetch_info(ref)
    argv = read_argv_log(bindir)[0]
    assert argv[argv.index("--cookies-from-browser") + 1] == "firefox"


async def test_rejects_unexpected_extractor(settings: Settings, tmp_path: Path) -> None:
    info = load_fixture_json("ytdlp_youtube.json") | {"extractor_key": "Generic"}
    binary = fake_ytdlp(tmp_path / "bin", info)
    ref = parse_video_url("https://youtu.be/dQw4w9WgXcQ", ALLOWED)
    with pytest.raises(VideoKnowledgeError) as exc:
        await _extractor(settings, binary).fetch_info(ref)
    assert exc.value.code == ErrorCode.UNSUPPORTED_CONTENT


async def test_rejects_redirect_to_foreign_host(settings: Settings, tmp_path: Path) -> None:
    info = load_fixture_json("ytdlp_youtube.json") | {"webpage_url": "https://evil.example/watch"}
    binary = fake_ytdlp(tmp_path / "bin", info)
    ref = parse_video_url("https://youtu.be/dQw4w9WgXcQ", ALLOWED)
    with pytest.raises(VideoKnowledgeError) as exc:
        await _extractor(settings, binary).fetch_info(ref)
    assert exc.value.code == ErrorCode.DOMAIN_NOT_ALLOWED


@pytest.mark.parametrize(
    ("stderr", "code"),
    [
        (
            "ERROR: [youtube] abc: Video unavailable. This video has been removed\n",
            ErrorCode.VIDEO_UNAVAILABLE,
        ),
        (
            "ERROR: [youtube] abc: Private video. Sign in if you've been granted access\n",
            ErrorCode.VIDEO_UNAVAILABLE,
        ),
        ("ERROR: Unsupported URL: https://x\n", ErrorCode.UNSUPPORTED_CONTENT),
        (
            "ERROR: No suitable extractor found for URL https://x.com/i/article/2130338032037294080\n",
            ErrorCode.UNSUPPORTED_CONTENT,
        ),
        (
            "ERROR: [youtube] abc: Unable to download API page: timed out\n",
            ErrorCode.EXTRACTION_FAILED,
        ),
    ],
)
async def test_failure_classification(
    settings: Settings, tmp_path: Path, stderr: str, code: ErrorCode
) -> None:
    binary = fake_ytdlp(tmp_path / "bin", None, stderr=stderr, returncode=1)
    ref = parse_video_url("https://youtu.be/dQw4w9WgXcQ", ALLOWED)
    with pytest.raises(VideoKnowledgeError) as exc:
        await _extractor(settings, binary).fetch_info(ref)
    assert exc.value.code == code
    assert "Traceback" not in exc.value.message
    if "/i/article/" in stderr:
        assert "extract_web_page" in (exc.value.recovery or "")


async def test_limits(settings: Settings, tmp_path: Path) -> None:
    info = load_fixture_json("ytdlp_youtube.json") | {"duration": 5 * 3600}
    binary = fake_ytdlp(tmp_path / "bin", info)
    ref = parse_video_url("https://youtu.be/dQw4w9WgXcQ", ALLOWED)
    extractor = _extractor(settings, binary)
    md = await extractor.fetch_metadata(ref)
    with pytest.raises(VideoKnowledgeError) as exc:
        extractor.check_limits(md)
    assert exc.value.code == ErrorCode.LIMIT_EXCEEDED
    live = md.model_copy(update={"duration_seconds": 60, "live_status": "is_live"})
    with pytest.raises(VideoKnowledgeError):
        extractor.check_limits(live)


async def test_missing_binary_is_reported(settings: Settings) -> None:
    settings.extractor.binary = "/nonexistent/yt-dlp"
    ref = parse_video_url("https://youtu.be/dQw4w9WgXcQ", ALLOWED)
    with pytest.raises(VideoKnowledgeError) as exc:
        await YtDlpExtractor(settings).fetch_info(ref)
    assert exc.value.code == ErrorCode.DEPENDENCY_MISSING


async def test_x_playlist_is_unwrapped(settings: Settings, tmp_path: Path) -> None:
    entry = load_fixture_json("ytdlp_x.json")
    info = {"_type": "playlist", "title": "post", "entries": [entry], "extractor_key": "Twitter"}
    binary = fake_ytdlp(tmp_path / "bin", info)
    ref = parse_video_url("https://x.com/exampledev/status/1888888888888888888", ALLOWED)
    md = await _extractor(settings, binary).fetch_metadata(ref)
    assert md.platform == "x"
    assert md.duration_seconds == 95
    argv = read_argv_log(tmp_path / "bin")[0]
    assert argv[argv.index("--use-extractors") + 1] == "twitter"
