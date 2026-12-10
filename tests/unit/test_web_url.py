import hashlib

import pytest

from video_knowledge_mcp.errors import ErrorCode, VideoKnowledgeError
from video_knowledge_mcp.web.url import normalize_web_url, page_id_for

VIDEO = ["youtube.com", "youtu.be", "x.com", "twitter.com"]


def test_lowercases_scheme_and_host_drops_fragment_and_defaults_path() -> None:
    assert normalize_web_url("HTTPS://Example.COM#top", VIDEO) == "https://example.com/"
    assert normalize_web_url("https://example.com/a/b#frag", VIDEO) == "https://example.com/a/b"


def test_drops_tracking_params_and_keeps_the_rest_in_order() -> None:
    url = "https://example.com/p?b=2&utm_source=x&a=1&fbclid=z&UTM_medium=m&gclid=1&ref_src=t&c="
    assert normalize_web_url(url, VIDEO) == "https://example.com/p?b=2&a=1&c="


def test_strips_angle_brackets_and_surrounding_space() -> None:
    assert normalize_web_url("  <https://example.com/x>  ", VIDEO) == "https://example.com/x"


@pytest.mark.parametrize(
    "url",
    [
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        "https://youtu.be/dQw4w9WgXcQ",
        "https://x.com/u/status/1",
        "https://mobile.twitter.com/u/status/1",
    ],
)
def test_video_domains_are_refused_with_pointer_to_video_tools(url: str) -> None:
    with pytest.raises(VideoKnowledgeError) as info:
        normalize_web_url(url, VIDEO)
    assert info.value.code is ErrorCode.UNSUPPORTED_CONTENT
    assert "inspect_video" in (info.value.recovery or "")
    assert "start_transcription" in (info.value.recovery or "")


@pytest.mark.parametrize(
    ("url", "code"),
    [
        ("", ErrorCode.INVALID_URL),
        ("ftp://example.com/a", ErrorCode.INVALID_URL),
        ("https://user:pw@example.com/", ErrorCode.INVALID_URL),
        ("https://example.com:8080/", ErrorCode.INVALID_URL),
        ("https://example.com/a b", ErrorCode.INVALID_URL),
        ("http://127.0.0.1/", ErrorCode.DOMAIN_NOT_ALLOWED),
        ("http://[::1]/", ErrorCode.DOMAIN_NOT_ALLOWED),
        ("http://localhost/", ErrorCode.DOMAIN_NOT_ALLOWED),
        ("http://nas.local/", ErrorCode.DOMAIN_NOT_ALLOWED),
        ("https://" + "a" * 3000 + ".com", ErrorCode.INVALID_URL),
    ],
)
def test_shared_rules_reject_unsafe_urls(url: str, code: ErrorCode) -> None:
    with pytest.raises(VideoKnowledgeError) as info:
        normalize_web_url(url, VIDEO)
    assert info.value.code is code
    assert "YouTube" not in (info.value.recovery or "")


def test_page_id_is_first_16_hex_of_sha256() -> None:
    url = "https://example.com/a"
    assert page_id_for(url) == hashlib.sha256(url.encode()).hexdigest()[:16]
    assert len(page_id_for(url)) == 16


@pytest.mark.parametrize(
    ("url", "code"),
    [
        ("https://youtube。com/watch?v=dQw4w9WgXcQ", ErrorCode.UNSUPPORTED_CONTENT),
        ("https://ｙｏｕｔｕｂｅ.com/watch?v=dQw4w9WgXcQ", ErrorCode.INVALID_URL),
        ("http://ｌｏｃａｌｈｏｓｔ/", ErrorCode.INVALID_URL),
        ("http://localhost。/", ErrorCode.DOMAIN_NOT_ALLOWED),
    ],
)
def test_unicode_hosts_are_checked_in_the_form_that_is_fetched(url: str, code: ErrorCode) -> None:
    with pytest.raises(VideoKnowledgeError) as info:
        normalize_web_url(url, VIDEO)
    assert info.value.code is code


def test_internationalized_host_is_stored_in_its_ascii_form() -> None:
    assert normalize_web_url("https://Exámple.com/a", VIDEO) == "https://xn--exmple-qta.com/a"
