"""Safe HTTP fetching of web pages.

Every hop (the first URL and each redirect) is validated with the shared URL
rules and resolved through DNS; all resolved addresses must be public. Redirects
are followed manually so no hop escapes validation.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from urllib.parse import urljoin

import httpx2

from ..errors import ErrorCode, Stage, VideoKnowledgeError
from ..settings import WebSettings
from .url import normalize_hop_url

Resolver = Callable[[str], Awaitable[list[str]]]

_HTML_TYPES = frozenset({"text/html", "application/xhtml+xml"})
_JSON_TYPES = frozenset({"application/json"})
_HTML_ACCEPT = "text/html,application/xhtml+xml;q=0.9,*/*;q=0.1"
_REDIRECT_STATUSES = {301, 302, 303, 307, 308}


@dataclass(frozen=True)
class FetchedPage:
    requested_url: str
    final_url: str
    html: str


_NAT64 = ipaddress.IPv6Network("64:ff9b::/96")


async def default_resolver(host: str) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]


def _is_public(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    elif isinstance(ip, ipaddress.IPv6Address) and ip in _NAT64:
        # On a NAT64 network 64:ff9b::a.b.c.d reaches the embedded IPv4 address.
        ip = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    return ip.is_global and not ip.is_multicast


def _access_error(
    code: ErrorCode, message: str, recovery: str, *, retryable: bool = False
) -> VideoKnowledgeError:
    return VideoKnowledgeError(
        code, message, recovery=recovery, stage=Stage.ACCESS, retryable=retryable
    )


def _status_error(status: int) -> VideoKnowledgeError:
    code = ErrorCode.PAGE_UNAVAILABLE
    if status in (404, 410):
        return _access_error(code, f"The page does not exist (HTTP {status}).", "Check the URL.")
    if status in (401, 403):
        return _access_error(
            code,
            f"The site refused access (HTTP {status}).",
            "The site blocks automated access or needs a login; the page cannot be read.",
        )
    if status == 429 or status >= 500:
        return _access_error(
            code,
            f"The site is unavailable or rate-limiting (HTTP {status}).",
            "Retry later.",
            retryable=True,
        )
    return _access_error(code, f"Unexpected HTTP status {status}.", "Check the URL.")


class WebFetcher:
    def __init__(
        self,
        settings: WebSettings,
        *,
        resolver: Resolver | None = None,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        self._settings = settings
        self._resolver = resolver or default_resolver
        self._transport = transport

    async def fetch(self, url: str) -> FetchedPage:
        return await self._get(url, _HTML_ACCEPT, _HTML_TYPES)

    async def fetch_json(self, url: str) -> object:
        """A JSON API response, with the same address checks and limits as a page."""
        page = await self._get(url, "application/json", _JSON_TYPES)
        try:
            return json.loads(page.html)
        except json.JSONDecodeError as exc:
            raise _access_error(
                ErrorCode.PAGE_UNAVAILABLE, "The service returned invalid JSON.", "Retry later."
            ) from exc

    async def _get(self, url: str, accept: str, types: frozenset[str]) -> FetchedPage:
        deadline = self._settings.fetch_deadline_seconds
        try:
            async with asyncio.timeout(deadline):
                return await self._get_within_deadline(url, accept, types)
        except TimeoutError as exc:
            raise VideoKnowledgeError(
                ErrorCode.TIMEOUT,
                f"The page took longer than {deadline} s to download.",
                recovery="Retry later or raise [web] fetch_deadline_seconds.",
                stage=Stage.ACCESS,
                retryable=True,
            ) from exc

    async def _get_within_deadline(
        self, url: str, accept: str, types: frozenset[str]
    ) -> FetchedPage:
        current = normalize_hop_url(url)
        requested = current
        timeout = self._settings.timeout_seconds
        try:
            async with httpx2.AsyncClient(
                transport=self._transport,
                follow_redirects=False,
                # A proxy resolves names itself, past the public-address check.
                trust_env=False,
                timeout=timeout,
                headers={
                    "User-Agent": self._settings.user_agent,
                    "Accept": accept,
                },
            ) as client:
                for _ in range(self._settings.max_redirects + 1):
                    await self._check_host(current)
                    async with client.stream("GET", current) as response:
                        if response.status_code in _REDIRECT_STATUSES:
                            location = response.headers.get("location")
                            if not location:
                                raise _status_error(response.status_code)
                            current = normalize_hop_url(urljoin(current, location))
                            continue
                        if not 200 <= response.status_code < 300:
                            raise _status_error(response.status_code)
                        html = await self._read_body(response, types)
                        return FetchedPage(requested, current, html)
        except httpx2.InvalidURL as exc:
            raise VideoKnowledgeError(
                ErrorCode.INVALID_URL,
                f"The page redirected to an unusable URL ({exc}).",
                recovery="Open the page in a browser and paste its final URL.",
                stage=Stage.ACCESS,
            ) from exc
        except httpx2.TimeoutException as exc:
            raise VideoKnowledgeError(
                ErrorCode.TIMEOUT,
                f"The page did not respond within {timeout} s.",
                recovery="Retry later or raise [web] timeout_seconds.",
                stage=Stage.ACCESS,
                retryable=True,
            ) from exc
        except httpx2.HTTPError as exc:
            raise _access_error(
                ErrorCode.PAGE_UNAVAILABLE,
                f"The page could not be fetched ({type(exc).__name__}).",
                "Check the URL and the network connection.",
                retryable=True,
            ) from exc
        raise VideoKnowledgeError(
            ErrorCode.PAGE_UNAVAILABLE,
            f"Too many redirects (more than {self._settings.max_redirects}).",
            recovery="Open the page in a browser and paste its final URL.",
            stage=Stage.ACCESS,
        )

    async def _check_host(self, url: str) -> None:
        host = httpx2.URL(url).host
        # Residual risk: DNS is resolved here and again by the connection
        # (resolve-then-connect), so DNS rebinding between the two is not prevented.
        try:
            addresses = await self._resolver(host)
        except OSError as exc:
            raise _access_error(
                ErrorCode.PAGE_UNAVAILABLE,
                f"The host '{host}' could not be resolved.",
                "Check the URL.",
            ) from exc
        if not addresses or not all(_is_public(a) for a in addresses):
            raise VideoKnowledgeError(
                ErrorCode.DOMAIN_NOT_ALLOWED,
                f"The host '{host}' does not resolve to a public address.",
                recovery="Only public web pages can be fetched.",
                stage=Stage.INPUT,
            )

    async def _read_body(self, response: httpx2.Response, types: frozenset[str]) -> str:
        limit = self._settings.max_page_mb * 1024 * 1024
        mime = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if mime not in types:
            hint = " PDFs are not supported yet." if mime == "application/pdf" else ""
            raise VideoKnowledgeError(
                ErrorCode.UNSUPPORTED_CONTENT,
                f"The URL serves '{mime or 'unknown'}', not an HTML page.{hint}",
                recovery="Only HTML pages (blog posts, news articles) are supported.",
                stage=Stage.ACCESS,
            )
        too_big = VideoKnowledgeError(
            ErrorCode.LIMIT_EXCEEDED,
            f"The page is larger than {self._settings.max_page_mb} MB.",
            recovery="Raise [web] max_page_mb if the page is legitimate.",
            stage=Stage.ACCESS,
        )
        declared = response.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > limit:
            raise too_big
        body = bytearray()
        async for chunk in response.aiter_bytes():
            body.extend(chunk)
            if len(body) > limit:
                raise too_big
        encoding = response.charset_encoding or "utf-8"
        try:
            return bytes(body).decode(encoding, errors="replace")
        except LookupError:
            return bytes(body).decode("utf-8", errors="replace")
