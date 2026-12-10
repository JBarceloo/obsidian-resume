import httpx2
import pytest

from video_knowledge_mcp.errors import ErrorCode, Stage, VideoKnowledgeError
from video_knowledge_mcp.settings import WebSettings
from video_knowledge_mcp.web.fetcher import WebFetcher

HTML = {"content-type": "text/html; charset=utf-8"}


def resolver_for(mapping: dict[str, list[str]]):
    seen: list[str] = []

    async def resolve(host: str) -> list[str]:
        seen.append(host)
        if host not in mapping:
            raise OSError("no such host")
        return mapping[host]

    resolve.seen = seen  # type: ignore[attr-defined]
    return resolve


PUBLIC = {"example.com": ["93.184.216.34"], "other.org": ["8.8.8.8"]}


def fetcher(handler, mapping=None, **settings) -> WebFetcher:
    return WebFetcher(
        WebSettings(**settings),
        resolver=resolver_for(PUBLIC if mapping is None else mapping),
        transport=httpx2.MockTransport(handler),
    )


async def fail(fetch: WebFetcher, url: str) -> VideoKnowledgeError:
    with pytest.raises(VideoKnowledgeError) as info:
        await fetch.fetch(url)
    return info.value


async def test_plain_200_returns_html_and_sends_user_agent() -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, headers=HTML, content="<p>café</p>".encode())

    page = await fetcher(handler, user_agent="UA/1").fetch("https://Example.com/a?utm_source=x")
    assert page.requested_url == "https://example.com/a"
    assert page.final_url == "https://example.com/a"
    assert page.html == "<p>café</p>"
    assert seen[0].headers["user-agent"] == "UA/1"
    assert str(seen[0].url) == "https://example.com/a"


async def test_uses_response_charset_and_falls_back_to_replacement() -> None:
    def latin(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200, headers={"content-type": "text/html; charset=iso-8859-1"}, content=b"caf\xe9"
        )

    def bogus(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200, headers={"content-type": "text/html; charset=nope"}, content=b"ok \xff"
        )

    assert (await fetcher(latin).fetch("https://example.com/")).html == "café"
    assert (await fetcher(bogus).fetch("https://example.com/")).html == "ok �"


async def test_redirect_chain_is_followed_and_final_url_normalized() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/start":
            return httpx2.Response(301, headers={"location": "/mid?utm_medium=x&a=1"})
        if request.url.path == "/mid":
            return httpx2.Response(302, headers={"location": "https://other.org/final#x"})
        return httpx2.Response(200, headers=HTML, content=b"<p>hi</p>")

    resolver = resolver_for(PUBLIC)
    fetch = WebFetcher(WebSettings(), resolver=resolver, transport=httpx2.MockTransport(handler))
    page = await fetch.fetch("https://example.com/start")
    assert page.requested_url == "https://example.com/start"
    assert page.final_url == "https://other.org/final"
    assert resolver.seen == ["example.com", "example.com", "other.org"]  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    "address",
    ["127.0.0.1", "10.1.2.3", "169.254.169.254", "::1", "::ffff:127.0.0.1", "192.168.0.5"],
)
async def test_redirect_to_non_public_resolution_is_refused(address: str) -> None:
    requested: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requested.append(request.url.host)
        return httpx2.Response(302, headers={"location": "https://internal.example.net/x"})

    mapping = {**PUBLIC, "internal.example.net": [address]}
    error = await fail(fetcher(handler, mapping), "https://example.com/")
    assert error.code is ErrorCode.DOMAIN_NOT_ALLOWED
    assert error.stage is Stage.INPUT
    assert requested == ["example.com"]


async def test_first_hop_is_validated_too() -> None:
    def handler(_: httpx2.Request) -> httpx2.Response:
        raise AssertionError("must not connect")

    error = await fail(fetcher(handler, {"example.com": ["127.0.0.1"]}), "https://example.com/")
    assert error.code is ErrorCode.DOMAIN_NOT_ALLOWED


async def test_any_non_public_address_among_several_is_refused() -> None:
    def handler(_: httpx2.Request) -> httpx2.Response:
        raise AssertionError("must not connect")

    mapping = {"example.com": ["93.184.216.34", "10.0.0.1"]}
    assert (await fail(fetcher(handler, mapping), "https://example.com/")).code is (
        ErrorCode.DOMAIN_NOT_ALLOWED
    )


async def test_unresolvable_host_is_page_unavailable() -> None:
    def handler(_: httpx2.Request) -> httpx2.Response:
        raise AssertionError("must not connect")

    error = await fail(fetcher(handler, {}), "https://example.com/")
    assert error.code is ErrorCode.PAGE_UNAVAILABLE
    assert error.stage is Stage.ACCESS


@pytest.mark.parametrize(
    "target", ["http://127.0.0.1/admin", "http://[::1]/", "https://u:p@x.org/"]
)
async def test_redirect_to_ip_literal_or_credentials_is_refused(target: str) -> None:
    def handler(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(302, headers={"location": target})

    error = await fail(fetcher(handler), "https://example.com/")
    assert error.code in {ErrorCode.DOMAIN_NOT_ALLOWED, ErrorCode.INVALID_URL}
    assert error.stage is Stage.INPUT


async def test_too_many_redirects() -> None:
    calls = 0

    def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        return httpx2.Response(302, headers={"location": f"/r{calls}"})

    error = await fail(fetcher(handler, max_redirects=2), "https://example.com/")
    assert error.code is ErrorCode.PAGE_UNAVAILABLE
    assert "redirects" in error.message
    assert calls == 3


async def test_exactly_max_redirects_is_allowed() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path in {"/", "/a"}:
            return httpx2.Response(
                302, headers={"location": "/a" if request.url.path == "/" else "/b"}
            )
        return httpx2.Response(200, headers=HTML, content=b"ok")

    page = await fetcher(handler, max_redirects=2).fetch("https://example.com/")
    assert page.final_url == "https://example.com/b"


async def test_size_cap_by_content_length() -> None:
    def handler(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200, headers={**HTML, "content-length": str(2 * 1024 * 1024)}, content=b"x"
        )

    # content-length mismatch is irrelevant: the declared size is refused first
    error = await fail(fetcher(handler, max_page_mb=1), "https://example.com/")
    assert error.code is ErrorCode.LIMIT_EXCEEDED
    assert error.stage is Stage.ACCESS


async def test_size_cap_while_streaming() -> None:
    def handler(_: httpx2.Request) -> httpx2.Response:
        async def chunks():
            for _ in range(3):
                yield b"x" * (512 * 1024)

        return httpx2.Response(200, headers=HTML, content=chunks())

    error = await fail(fetcher(handler, max_page_mb=1), "https://example.com/")
    assert error.code is ErrorCode.LIMIT_EXCEEDED


@pytest.mark.parametrize("mime", ["application/json", "image/png", ""])
async def test_non_html_is_refused(mime: str) -> None:
    def handler(_: httpx2.Request) -> httpx2.Response:
        headers = {"content-type": mime} if mime else {}
        return httpx2.Response(200, headers=headers, content=b"data")

    error = await fail(fetcher(handler), "https://example.com/")
    assert error.code is ErrorCode.UNSUPPORTED_CONTENT
    assert "HTML page or a PDF" in error.message


PDF_BYTES = b"%PDF-1.4\n" + b"x" * 100


@pytest.mark.parametrize(
    "mime", ["application/pdf", "application/x-pdf", "application/octet-stream"]
)
async def test_pdf_is_returned_as_bytes(mime: str) -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, headers={"content-type": mime}, content=PDF_BYTES)

    page = await fetcher(handler).fetch("https://example.com/paper.pdf")
    assert page.content_type == "application/pdf"
    assert page.data == PDF_BYTES
    assert page.html == ""
    assert "application/pdf" in seen[0].headers["accept"]


@pytest.mark.parametrize("mime", ["application/pdf", "application/octet-stream"])
async def test_pdf_label_without_pdf_bytes_is_refused(mime: str) -> None:
    def handler(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, headers={"content-type": mime}, content=b"<html>login</html>")

    error = await fail(fetcher(handler), "https://example.com/paper.pdf")
    assert error.code is ErrorCode.UNSUPPORTED_CONTENT
    assert "not a PDF" in error.message


async def test_pdf_size_uses_its_own_limit() -> None:
    big = b"%PDF-1.4\n" + b"x" * (2 * 1024 * 1024)

    def handler(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, headers={"content-type": "application/pdf"}, content=big)

    page = await fetcher(handler, max_page_mb=1, max_pdf_mb=3).fetch("https://example.com/a.pdf")
    assert page.data == big
    error = await fail(fetcher(handler, max_page_mb=5, max_pdf_mb=1), "https://example.com/a.pdf")
    assert error.code is ErrorCode.LIMIT_EXCEEDED
    assert "PDF is larger than 1 MB" in error.message
    assert "max_pdf_mb" in (error.recovery or "")


async def test_json_api_still_refuses_a_pdf() -> None:
    def handler(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, headers={"content-type": "application/pdf"}, content=PDF_BYTES)

    with pytest.raises(VideoKnowledgeError) as info:
        await fetcher(handler).fetch_json("https://example.com/api")
    assert info.value.code is ErrorCode.UNSUPPORTED_CONTENT


async def test_xhtml_is_accepted() -> None:
    def handler(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200, headers={"content-type": "application/xhtml+xml"}, content=b"<p/>"
        )

    assert (await fetcher(handler).fetch("https://example.com/")).html == "<p/>"


@pytest.mark.parametrize(
    ("status", "retryable"),
    [
        (404, False),
        (410, False),
        (401, False),
        (403, False),
        (429, True),
        (500, True),
        (503, True),
        (418, False),
    ],
)
async def test_http_errors(status: int, retryable: bool) -> None:
    def handler(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(status, headers=HTML, content=b"nope")

    error = await fail(fetcher(handler), "https://example.com/")
    assert error.code is ErrorCode.PAGE_UNAVAILABLE
    assert error.retryable is retryable
    assert error.stage is Stage.ACCESS
    if status in (401, 403):
        assert "login" in (error.recovery or "")


async def test_timeout_is_retryable() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("slow", request=request)

    error = await fail(fetcher(handler), "https://example.com/")
    assert error.code is ErrorCode.TIMEOUT
    assert error.retryable is True


async def test_connection_error_is_retryable_page_unavailable() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("boom", request=request)

    error = await fail(fetcher(handler), "https://example.com/")
    assert error.code is ErrorCode.PAGE_UNAVAILABLE
    assert error.retryable is True


async def test_redirect_without_location_is_an_error() -> None:
    def handler(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(302)

    assert (await fail(fetcher(handler), "https://example.com/")).code is ErrorCode.PAGE_UNAVAILABLE


async def test_video_domain_is_not_refused_on_hops() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.host == "example.com":
            return httpx2.Response(302, headers={"location": "https://www.youtube.com/watch?v=x"})
        return httpx2.Response(200, headers=HTML, content=b"ok")

    mapping = {**PUBLIC, "www.youtube.com": ["142.250.0.1"]}
    page = await fetcher(handler, mapping).fetch("https://example.com/")
    assert page.final_url == "https://www.youtube.com/watch?v=x"


def _ok(_: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(200, headers=HTML, content=b"<p>ok</p>")


@pytest.mark.parametrize("address", ["224.0.0.1", "ff02::1", "64:ff9b::7f00:1", "64:ff9b::a00:1"])
async def test_multicast_and_nat64_wrapped_private_addresses_are_refused(address: str) -> None:
    error = await fail(fetcher(_ok, {"example.com": [address]}), "https://example.com/")
    assert error.code == ErrorCode.DOMAIN_NOT_ALLOWED


async def test_nat64_wrapped_public_address_is_allowed() -> None:
    page = await fetcher(_ok, {"example.com": ["64:ff9b::808:808"]}).fetch("https://example.com/")
    assert page.html == "<p>ok</p>"


async def test_proxy_environment_variables_are_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    # A proxy resolves names itself, past the public-address check; httpx2 only
    # reads proxy variables when no transport is injected, so check the client.
    created: list[dict] = []
    real_client = httpx2.AsyncClient

    def spy(**kwargs):
        created.append(kwargs)
        return real_client(**kwargs)

    monkeypatch.setattr(httpx2, "AsyncClient", spy)

    def handler(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, headers=HTML, content=b"<p>ok</p>")

    await fetcher(handler).fetch("https://example.com/")
    assert created and created[0].get("trust_env") is False


async def test_redirect_to_an_unusable_unicode_host_is_invalid_url() -> None:
    def handler(_: httpx2.Request) -> httpx2.Response:
        # Servers send raw UTF-8 bytes; httpx2 decodes header bytes as Latin-1.
        return httpx2.Response(302, headers={"location": "http://ｌｏｃａｌｈｏｓｔ/".encode()})

    error = await fail(fetcher(handler), "https://example.com/")
    assert error.code is ErrorCode.INVALID_URL


async def test_a_slow_drip_page_hits_the_total_deadline() -> None:
    import asyncio

    class SlowBody(httpx2.AsyncByteStream):
        async def __aiter__(self):
            for _ in range(20):
                await asyncio.sleep(0.2)  # each chunk is well within the read timeout
                yield b"<p>x</p>"

    def handler(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, headers=HTML, stream=SlowBody())

    error = await fail(fetcher(handler, fetch_deadline_seconds=1), "https://example.com/")
    assert error.code is ErrorCode.TIMEOUT
    assert "1 s" in error.message
    assert error.retryable
