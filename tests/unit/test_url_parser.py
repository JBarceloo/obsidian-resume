import pytest

from video_knowledge_mcp.errors import ErrorCode, VideoKnowledgeError
from video_knowledge_mcp.video.url_parser import is_allowed_host, parse_video_url

ALLOWED = ["youtube.com", "youtu.be", "x.com", "twitter.com"]


@pytest.mark.parametrize(
    "url",
    [
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        "https://youtube.com/watch?v=dQw4w9WgXcQ&t=42s&list=PL123",
        "http://m.youtube.com/watch?feature=share&v=dQw4w9WgXcQ",
        "https://music.youtube.com/watch?v=dQw4w9WgXcQ",
        "https://youtu.be/dQw4w9WgXcQ?si=abc",
        "https://www.youtube.com/shorts/dQw4w9WgXcQ",
        "https://www.youtube.com/live/dQw4w9WgXcQ?feature=shared",
        "https://www.youtube.com/embed/dQw4w9WgXcQ",
        "  <https://www.youtube.com/watch?v=dQw4w9WgXcQ>  ",
    ],
)
def test_youtube_variants_resolve_to_canonical(url: str) -> None:
    ref = parse_video_url(url, ALLOWED)
    assert ref.platform == "youtube"
    assert ref.video_id == "dQw4w9WgXcQ"
    assert ref.canonical_url == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    assert ref.source_key == "youtube:dQw4w9WgXcQ"


@pytest.mark.parametrize(
    ("url", "canonical"),
    [
        (
            "https://x.com/exampledev/status/1888888888888888888",
            "https://x.com/exampledev/status/1888888888888888888",
        ),
        (
            "https://twitter.com/exampledev/status/1888888888888888888?s=20",
            "https://x.com/exampledev/status/1888888888888888888",
        ),
        (
            "https://mobile.twitter.com/exampledev/status/1888888888888888888/video/1",
            "https://x.com/exampledev/status/1888888888888888888",
        ),
        (
            "https://x.com/i/status/1888888888888888888",
            "https://x.com/i/status/1888888888888888888",
        ),
        (
            "https://x.com/i/web/status/1888888888888888888",
            "https://x.com/i/status/1888888888888888888",
        ),
    ],
)
def test_x_variants(url: str, canonical: str) -> None:
    ref = parse_video_url(url, ALLOWED)
    assert ref.platform == "x"
    assert ref.video_id == "1888888888888888888"
    assert ref.canonical_url == canonical


@pytest.mark.parametrize(
    ("url", "code"),
    [
        ("file:///etc/passwd", ErrorCode.INVALID_URL),
        ("ftp://youtube.com/watch?v=dQw4w9WgXcQ", ErrorCode.INVALID_URL),
        ("javascript:alert(1)", ErrorCode.INVALID_URL),
        ("https://localhost/watch?v=dQw4w9WgXcQ", ErrorCode.DOMAIN_NOT_ALLOWED),
        ("http://127.0.0.1/watch?v=dQw4w9WgXcQ", ErrorCode.DOMAIN_NOT_ALLOWED),
        ("http://[::1]/watch?v=dQw4w9WgXcQ", ErrorCode.DOMAIN_NOT_ALLOWED),
        ("http://10.0.0.5/watch?v=dQw4w9WgXcQ", ErrorCode.DOMAIN_NOT_ALLOWED),
        ("http://169.254.169.254/latest/meta-data", ErrorCode.DOMAIN_NOT_ALLOWED),
        ("https://evil.com/watch?v=dQw4w9WgXcQ", ErrorCode.DOMAIN_NOT_ALLOWED),
        ("https://youtube.com.evil.com/watch?v=dQw4w9WgXcQ", ErrorCode.DOMAIN_NOT_ALLOWED),
        ("https://notyoutube.com/watch?v=dQw4w9WgXcQ", ErrorCode.DOMAIN_NOT_ALLOWED),
        ("https://user:pass@youtube.com/watch?v=dQw4w9WgXcQ", ErrorCode.INVALID_URL),
        ("https://youtube.com@evil.com/watch?v=dQw4w9WgXcQ", ErrorCode.INVALID_URL),
        ("https://youtube.com:8443/watch?v=dQw4w9WgXcQ", ErrorCode.INVALID_URL),
        ("https://www.youtube.com/watch?v=dQw4w9WgXcQ --exec rm", ErrorCode.INVALID_URL),
        ("https://www.youtube.com/playlist?list=PL123", ErrorCode.UNSUPPORTED_CONTENT),
        ("https://www.youtube.com/@channel", ErrorCode.UNSUPPORTED_CONTENT),
        ("https://www.youtube.com/watch?v=short", ErrorCode.UNSUPPORTED_CONTENT),
        ("https://x.com/exampledev", ErrorCode.UNSUPPORTED_CONTENT),
        ("https://x.com/i/spaces/1abc", ErrorCode.UNSUPPORTED_CONTENT),
        ("https://x.com/exampledev/status/notanumber", ErrorCode.INVALID_URL),
        ("", ErrorCode.INVALID_URL),
    ],
)
def test_rejections(url: str, code: ErrorCode) -> None:
    with pytest.raises(VideoKnowledgeError) as info:
        parse_video_url(url, ALLOWED)
    assert info.value.code == code


def test_allowlist_is_configurable() -> None:
    with pytest.raises(VideoKnowledgeError) as info:
        parse_video_url("https://x.com/a/status/1", ["youtube.com", "youtu.be"])
    assert info.value.code == ErrorCode.DOMAIN_NOT_ALLOWED


def test_is_allowed_host_requires_label_boundary() -> None:
    assert is_allowed_host("www.youtube.com.", ALLOWED)
    assert not is_allowed_host("fakeyoutube.com", ALLOWED)


@pytest.mark.parametrize(
    "url",
    ["https://evil.com\\.youtube.com/watch?v=dQw4w9WgXcQ", "https://x.com/u/status/12٣"],
)
def test_verifier_regressions_rejected(url: str) -> None:
    from video_knowledge_mcp.errors import VideoKnowledgeError
    from video_knowledge_mcp.video.url_parser import parse_video_url

    with pytest.raises(VideoKnowledgeError):
        parse_video_url(url, ["youtube.com", "youtu.be", "x.com", "twitter.com"])
