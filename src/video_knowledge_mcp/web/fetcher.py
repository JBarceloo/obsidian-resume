"""Safe HTTP fetching of web pages.

Every hop (the first URL and each redirect) is validated with the shared URL
rules and resolved through DNS; all resolved addresses must be public. Redirects
are followed manually so no hop escapes validation.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import re
import socket
import zlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from urllib.parse import urljoin

import httpx2

from ..errors import ErrorCode, Stage, VideoKnowledgeError
from ..settings import WebSettings
from .url import normalize_hop_url

Resolver = Callable[[str], Awaitable[list[str]]]

PDF_TYPE = "application/pdf"
_HTML_TYPES = frozenset({"text/html", "application/xhtml+xml"})
# Some servers label PDFs loosely; the body must still start like a PDF.
_PDF_LABELS = frozenset({PDF_TYPE, "application/x-pdf", "application/octet-stream"})
_PAGE_TYPES = _HTML_TYPES | _PDF_LABELS
_JSON_TYPES = frozenset({"application/json"})
_HTML_ACCEPT = "text/html,application/xhtml+xml;q=0.9,application/pdf;q=0.8,*/*;q=0.1"
_PDF_MAGIC = b"%PDF-"
_REDIRECT_STATUSES = {301, 302, 303, 307, 308}
_META_CHARSET = re.compile(
    r"""<meta[^>]+charset\s*=\s*["']?\s*([A-Za-z0-9._-]+)""", re.IGNORECASE
)
_META_HTTP_EQUIV = re.compile(
    r"""<meta[^>]+http-equiv\s*=\s*["']?content-type["']?[^>]+content\s*=\s*["'][^"']*charset\s*=\s*([A-Za-z0-9._-]+)""",
    re.IGNORECASE,
)


def _sniff_html_charset(body: bytes) -> str | None:
    head = body[:4096].decode("ascii", errors="ignore")
    for pattern in (_META_CHARSET, _META_HTTP_EQUIV):
        match = pattern.search(head)
        if match:
            return match.group(1).strip()
    return None


class _BorrowedTransport(httpx2.AsyncBaseTransport):
    """Wraps a caller-supplied transport so closing the client does not close it."""

    def __init__(self, inner: httpx2.AsyncBaseTransport) -> None:
        self._inner = inner

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        return await self._inner.handle_async_request(request)

    async def aclose(self) -> None:
        return None


class _PinnedTransport(httpx2.AsyncHTTPTransport):
    """Resolves DNS once, validates all IPs are public, and connects directly with TLS SNI."""

    def __init__(self, resolve_public: Callable[[str], Awaitable[str]]) -> None:
        super().__init__()
        self._resolve_public = resolve_public

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        original_host = request.url.host
        ip = await self._resolve_public(original_host)
        if "host" not in request.headers:
            request.headers["host"] = request.url.netloc.decode("ascii")
        request.url = request.url.copy_with(host=ip)
        if request.url.scheme == "https":
            request.extensions["sni_hostname"] = original_host.encode("ascii")
        return await super().handle_async_request(request)


@dataclass(frozen=True)
class FetchedPage:
    requested_url: str
    final_url: str
    html: str  # decoded text; empty for a PDF
    content_type: str = "text/html"
    data: bytes = b""  # the raw bytes of a PDF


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
        """An HTML page (decoded) or a PDF (raw bytes in ``data``)."""
        return await self._get(url, _HTML_ACCEPT, _PAGE_TYPES)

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
        transport: httpx2.AsyncBaseTransport = (
            _BorrowedTransport(self._transport)
            if self._transport is not None
            else _PinnedTransport(self._resolve_public_host)
        )
        try:
            async with httpx2.AsyncClient(
                transport=transport,
                follow_redirects=False,
                # A proxy resolves names itself, past the public-address check.
                trust_env=False,
                timeout=timeout,
                headers={
                    "User-Agent": self._settings.user_agent,
                    "Accept": accept,
                    "Accept-Encoding": "gzip, deflate, identity",
                },
            ) as client:
                for _ in range(self._settings.max_redirects + 1):
                    if self._transport is not None:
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
                        return await self._read_body(response, types, requested, current)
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

    async def _resolve_public_host(self, host: str) -> str:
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
        return addresses[0]

    async def _check_host(self, url: str) -> None:
        await self._resolve_public_host(httpx2.URL(url).host)

    async def _read_body(
        self, response: httpx2.Response, types: frozenset[str], requested: str, final: str
    ) -> FetchedPage:
        mime = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if mime not in types:
            wanted = "an HTML page or a PDF" if PDF_TYPE in types else "the expected JSON"
            raise VideoKnowledgeError(
                ErrorCode.UNSUPPORTED_CONTENT,
                f"The URL serves '{mime or 'unknown'}', not {wanted}.",
                recovery="Only HTML pages (blog posts, news articles) and PDFs are supported.",
                stage=Stage.ACCESS,
            )
        is_pdf = mime in _PDF_LABELS
        body = await self._read_limited(response, pdf=is_pdf)
        if is_pdf:
            # The PDF header may follow some junk bytes, but within the first 1 KB.
            if _PDF_MAGIC not in body[:1024]:
                raise VideoKnowledgeError(
                    ErrorCode.UNSUPPORTED_CONTENT,
                    f"The URL is labelled '{mime}' but is not a PDF.",
                    recovery="The site may need a login; open the link in a browser.",
                    stage=Stage.ACCESS,
                )
            return FetchedPage(requested, final, "", PDF_TYPE, body)
        encoding = response.charset_encoding or _sniff_html_charset(body) or "utf-8"
        try:
            text = body.decode(encoding, errors="replace")
        except LookupError:
            text = body.decode("utf-8", errors="replace")
        return FetchedPage(requested, final, text, mime)

    async def _read_limited(self, response: httpx2.Response, *, pdf: bool) -> bytes:
        settings = self._settings
        megabytes = settings.max_pdf_mb if pdf else settings.max_page_mb
        limit = megabytes * 1024 * 1024
        too_big = VideoKnowledgeError(
            ErrorCode.LIMIT_EXCEEDED,
            f"The {'PDF' if pdf else 'page'} is larger than {megabytes} MB.",
            recovery=f"Raise [web] {'max_pdf_mb' if pdf else 'max_page_mb'} if it is legitimate.",
            stage=Stage.ACCESS,
        )
        declared = response.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > limit:
            raise too_big
        if response.is_stream_consumed:
            data = response.content
            if len(data) > limit:
                raise too_big
            return data
        encoding = response.headers.get("content-encoding", "").strip().lower()
        body = bytearray()
        if encoding in ("", "identity"):
            async for chunk in response.aiter_raw():
                body.extend(chunk)
                if len(body) > limit:
                    raise too_big
            return bytes(body)
        if encoding in ("gzip", "x-gzip", "deflate"):
            wbits = 16 + zlib.MAX_WBITS if "gzip" in encoding else zlib.MAX_WBITS
            decompressor = zlib.decompressobj(wbits)
            first_chunk = True
            async for raw in response.aiter_raw():
                if not raw:
                    continue
                remaining = limit - len(body) + 1
                try:
                    piece = decompressor.decompress(raw, remaining)
                except zlib.error as exc:
                    if first_chunk and encoding == "deflate":
                        decompressor = zlib.decompressobj(-zlib.MAX_WBITS)
                        try:
                            piece = decompressor.decompress(raw, remaining)
                        except zlib.error as raw_exc:
                            raise _access_error(
                                ErrorCode.PAGE_UNAVAILABLE,
                                "The response had corrupt compressed data.",
                                "Retry later.",
                            ) from raw_exc
                    else:
                        raise _access_error(
                            ErrorCode.PAGE_UNAVAILABLE,
                            "The response had corrupt compressed data.",
                            "Retry later.",
                        ) from exc
                first_chunk = False
                body.extend(piece)
                if len(body) > limit or decompressor.unconsumed_tail:
                    raise too_big
            try:
                tail = decompressor.flush(limit - len(body) + 1)
            except zlib.error as exc:
                raise _access_error(
                    ErrorCode.PAGE_UNAVAILABLE,
                    "The response had corrupt compressed data.",
                    "Retry later.",
                ) from exc
            body.extend(tail)
            if len(body) > limit:
                raise too_big
            return bytes(body)
        async for chunk in response.aiter_bytes():
            body.extend(chunk)
            if len(body) > limit:
                raise too_big
        return bytes(body)
