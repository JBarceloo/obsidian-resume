"""URL validation and parsing for supported platforms.

Only ``http``/``https`` URLs whose host belongs to the configured allowlist are
accepted. IP literals, credentials, explicit ports, local hosts and arbitrary
schemes are rejected before any network access happens.
"""

from __future__ import annotations

import ipaddress
import re
import socket
from collections.abc import Iterable
from urllib.parse import SplitResult, parse_qs, urlsplit

from ..errors import ErrorCode, Stage, VideoKnowledgeError
from ..models import VideoRef

_YOUTUBE_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
_X_STATUS_ID = re.compile(r"^[0-9]{1,25}$")
_X_USER = re.compile(r"^[A-Za-z0-9_]{1,30}$")
_MAX_URL_LENGTH = 2048

_YOUTUBE_HOSTS = ("youtube.com", "youtu.be")
_X_HOSTS = ("x.com", "twitter.com")
_YOUTUBE_PATH_PREFIXES = ("shorts", "live", "embed", "v", "e")


_VIDEO_RECOVERY = "Paste a public YouTube (youtube.com, youtu.be) or X (x.com/…/status/…) URL."


def _reject(
    message: str,
    code: ErrorCode = ErrorCode.INVALID_URL,
    recovery: str = _VIDEO_RECOVERY,
) -> VideoKnowledgeError:
    return VideoKnowledgeError(code, message, recovery=recovery, stage=Stage.INPUT)


def _host_matches(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


def normalize_host(host: str) -> str:
    return host.strip().lower().rstrip(".")


def _is_ip_literal(host: str) -> bool:
    """Detect standard IPv4/IPv6 as well as decimal, hex, octal, and short IPv4 forms."""
    bare = host.strip("[]")
    try:
        ipaddress.ip_address(bare)
        return True
    except ValueError:
        pass
    try:
        socket.inet_aton(bare)
        return True
    except OSError:
        pass
    # Pure-Python fallback for octal/hex/decimal/short IPv4 (1..4 numeric labels).
    parts = bare.split(".")
    if 1 <= len(parts) <= 4 and all(parts):
        for part in parts:
            try:
                if part.startswith(("0x", "0X")):
                    int(part, 16)
                elif part.startswith("0") and len(part) > 1:
                    int(part, 8)
                elif part.isdigit():
                    int(part, 10)
                else:
                    return False
            except ValueError:
                return False
        return True
    return False


def is_allowed_host(host: str, allowed_domains: Iterable[str]) -> bool:
    host = normalize_host(host)
    return any(_host_matches(host, normalize_host(domain)) for domain in allowed_domains)


def validate_public_url(raw_url: str, recovery: str = _VIDEO_RECOVERY) -> tuple[SplitResult, str]:
    """Shared URL rules for every source type; returns the parts and the normalized host.

    Rejects empty/oversized input, whitespace, non-http(s) schemes, backslashes,
    credentials, explicit ports, IP literals and local hosts. No network access.
    """
    url = (raw_url or "").strip().strip("<>")
    if not url:
        raise _reject("The URL is empty.", recovery=recovery)
    if len(url) > _MAX_URL_LENGTH:
        raise _reject("The URL is too long.", recovery=recovery)
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F or ch.isspace() for ch in url):
        raise _reject("The URL contains whitespace or control characters.", recovery=recovery)

    try:
        parts = urlsplit(url)
    except ValueError as exc:
        raise _reject("The URL could not be parsed.", recovery=recovery) from exc

    if parts.scheme.lower() not in {"http", "https"}:
        raise _reject("Only http(s) URLs are accepted.", recovery=recovery)
    if "\\" in parts.netloc:
        raise _reject("Backslashes are not allowed in the host.", recovery=recovery)
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise _reject("URLs with embedded credentials are not accepted.", recovery=recovery)
    try:
        port = parts.port
    except ValueError as exc:
        raise _reject("The URL has an invalid port.", recovery=recovery) from exc
    if port is not None:
        raise _reject("URLs with explicit ports are not accepted.", recovery=recovery)

    host = normalize_host(parts.hostname or "")
    if not host:
        raise _reject("The URL has no host.", recovery=recovery)
    if _is_ip_literal(host):
        raise _reject("IP addresses are not accepted.", ErrorCode.DOMAIN_NOT_ALLOWED, recovery)
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal", ".lan")):
        raise _reject("Local hosts are not accepted.", ErrorCode.DOMAIN_NOT_ALLOWED, recovery)
    return parts, host


def parse_video_url(raw_url: str, allowed_domains: Iterable[str]) -> VideoRef:
    """Validate ``raw_url`` and return a canonical :class:`VideoRef`."""
    allowed = [normalize_host(d) for d in allowed_domains]
    parts, host = validate_public_url(raw_url)
    if not any(_host_matches(host, domain) for domain in allowed):
        raise _reject(
            f"The domain '{host}' is not in the allowed list.", ErrorCode.DOMAIN_NOT_ALLOWED
        )

    if any(_host_matches(host, d) for d in _YOUTUBE_HOSTS):
        return _parse_youtube(host, parts.path, parts.query)
    if any(_host_matches(host, d) for d in _X_HOSTS):
        return _parse_x(parts.path)
    raise _reject(
        f"The domain '{host}' is allowed but no parser exists for it.",
        ErrorCode.UNSUPPORTED_CONTENT,
    )


def _parse_youtube(host: str, path: str, query: str) -> VideoRef:
    segments = [s for s in path.split("/") if s]
    video_id: str | None = None
    if _host_matches(host, "youtu.be"):
        video_id = segments[0] if segments else None
    elif segments and segments[0] == "watch":
        values = parse_qs(query).get("v", [])
        video_id = values[0] if values else None
    elif len(segments) >= 2 and segments[0] in _YOUTUBE_PATH_PREFIXES:
        video_id = segments[1]
    if not video_id or not _YOUTUBE_ID.match(video_id):
        raise _reject(
            "This YouTube URL does not point to a single video (playlists, channels and "
            "search pages are not supported).",
            ErrorCode.UNSUPPORTED_CONTENT,
        )
    return VideoRef(
        platform="youtube",
        video_id=video_id,
        canonical_url=f"https://www.youtube.com/watch?v={video_id}",
    )


def _parse_x(path: str) -> VideoRef:
    segments = [s for s in path.split("/") if s]
    # /<user>/status/<id>[/video/N|/photo/N] or /i/status/<id> or /i/web/status/<id>
    status_index = next((i for i, s in enumerate(segments) if s in {"status", "statuses"}), None)
    if status_index is None or status_index + 1 >= len(segments):
        raise _reject(
            "This X URL does not point to a post (expected x.com/<user>/status/<id>). "
            "Spaces, profiles and lists are not supported.",
            ErrorCode.UNSUPPORTED_CONTENT,
        )
    status_id = segments[status_index + 1]
    if not _X_STATUS_ID.match(status_id):
        raise _reject("The X post identifier is not valid.")
    user = segments[status_index - 1] if status_index >= 1 else None
    if user and user not in {"i", "web"} and _X_USER.match(user):
        canonical = f"https://x.com/{user}/status/{status_id}"
    else:
        canonical = f"https://x.com/i/status/{status_id}"
    return VideoRef(platform="x", video_id=status_id, canonical_url=canonical)
