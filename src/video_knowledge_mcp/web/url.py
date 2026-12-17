"""Normalization and identity of web page URLs."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from urllib.parse import parse_qsl, unquote_plus, urlencode, urlsplit, urlunsplit

import httpx2

from ..errors import ErrorCode, Stage, VideoKnowledgeError
from ..video.url_parser import is_allowed_host, validate_public_url

_WEB_RECOVERY = "Paste the public http(s) URL of a blog post or news article."
_TRACKING_PARAMS = frozenset(
    {
        "fbclid",
        "gclid",
        "dclid",
        "msclkid",
        "mc_cid",
        "mc_eid",
        "igshid",
        "yclid",
        "_hsenc",
        "_hsmi",
        "ref_src",
    }
)


def _is_tracking(name: str) -> bool:
    lowered = name.lower()
    return lowered.startswith("utm_") or lowered in _TRACKING_PARAMS


def _strip_tracking_raw(query: str) -> str:
    """Drop tracking parameters without decoding/re-encoding surviving query segments."""
    if not query:
        return ""
    kept: list[str] = []
    for segment in query.split("&"):
        if not segment:
            continue
        name = unquote_plus(segment.partition("=")[0])
        if not _is_tracking(name):
            kept.append(segment)
    return "&".join(kept)


def _normalize(raw_url: str) -> tuple[str, str]:
    """Validate with the shared URL rules; return (normalized URL, host)."""
    parts, host = validate_public_url(raw_url, _WEB_RECOVERY)
    # Check the host in the ASCII form httpx2 will connect to: full-width letters
    # or an ideographic dot must not slip a video or local host past the rules.
    try:
        ascii_host = httpx2.URL(f"http://{host}/").raw_host.decode("ascii").lower()
    except (httpx2.InvalidURL, UnicodeError) as exc:
        raise VideoKnowledgeError(
            ErrorCode.INVALID_URL,
            "The URL has an invalid host name.",
            recovery=_WEB_RECOVERY,
            stage=Stage.INPUT,
        ) from exc
    if ascii_host != host:
        parts, host = validate_public_url(parts._replace(netloc=ascii_host).geturl(), _WEB_RECOVERY)
    query = _strip_tracking_raw(parts.query)
    url = urlunsplit((parts.scheme.lower(), host, parts.path or "/", query, ""))
    return url, host


def normalize_web_url(raw_url: str, video_domains: Iterable[str]) -> str:
    """Normalize a user-supplied page URL; video platforms are refused."""
    url, host = _normalize(raw_url)
    if is_allowed_host(host, video_domains):
        raise VideoKnowledgeError(
            ErrorCode.UNSUPPORTED_CONTENT,
            f"'{host}' is a video platform, not a web page.",
            recovery="Use inspect_video and start_transcription for YouTube and X URLs.",
            stage=Stage.INPUT,
        )
    return url


def normalize_hop_url(raw_url: str) -> str:
    """Normalize a redirect target or final URL (no video-domain refusal)."""
    return _normalize(raw_url)[0]


def page_id_for(url: str) -> str:
    """Stable identifier of a normalized URL: first 16 hex chars of its sha256."""
    parts = urlsplit(url)
    if parts.query:
        pairs = [
            (k, v)
            for k, v in parse_qsl(parts.query, keep_blank_values=True)
            if not _is_tracking(k)
        ]
        url = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(pairs), ""))
    return hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
