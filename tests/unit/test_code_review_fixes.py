"""Regression tests covering fixes from CODE_REVIEW.md."""

from __future__ import annotations

import gzip
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace

import httpx2
import pytest

from video_knowledge_mcp import doctor, procs
from video_knowledge_mcp.articles import ArticleDraft, ArticleService
from video_knowledge_mcp.errors import ErrorCode, VideoKnowledgeError
from video_knowledge_mcp.jobs.manager import JobManager, idempotency_key
from video_knowledge_mcp.jobs.repository import JobRecord, Repository
from video_knowledge_mcp.knowledge.graph import GraphChange, GraphService, Proposal
from video_knowledge_mcp.knowledge.index import VaultIndex
from video_knowledge_mcp.knowledge.search import SearchEngine
from video_knowledge_mcp.knowledge.topics import TopicService
from video_knowledge_mcp.logging_setup import RedactingFilter
from video_knowledge_mcp.models import (
    JobStatus,
    TranscriptResult,
    TranscriptSegment,
    VideoMetadata,
    VideoRef,
)
from video_knowledge_mcp.procs import CommandResult
from video_knowledge_mcp.settings import Settings, WebSettings, load_settings
from video_knowledge_mcp.tools.transcript_tools import _page
from video_knowledge_mcp.transcription.caption_formats import (
    parse_json3,
    parse_srt,
)
from video_knowledge_mcp.transcription.gemini import GeminiTranscriptionProvider
from video_knowledge_mcp.transcription.whisper_cpp import parse_whisper_json
from video_knowledge_mcp.vault import frontmatter
from video_knowledge_mcp.vault.filesystem import FilesystemVault
from video_knowledge_mcp.video.extractor import YtDlpExtractor
from video_knowledge_mcp.video.url_parser import validate_public_url
from video_knowledge_mcp.web.extractor import DefuddleExtractor
from video_knowledge_mcp.web.fetcher import WebFetcher
from video_knowledge_mcp.web.pdf import text_blocks
from video_knowledge_mcp.web.service import WebPageService
from video_knowledge_mcp.web.url import normalize_web_url
from video_knowledge_mcp.web.x_article import article_markdown, parse_article


# ---------------------------------------------------------------------------
# 1. Frontmatter: trailing whitespace duplicate keys, block scalars, BOM
# ---------------------------------------------------------------------------
def test_frontmatter_set_list_handles_trailing_whitespace_and_bom() -> None:
    text = "\ufeff---\ntitle: Demo\ntopics:   \n  - AI\n---\nBody\n"
    updated = frontmatter.set_list(text, "topics", ["[[AI]]"])
    assert updated is not None
    assert updated.count("topics:") == 1
    props, _, _ = frontmatter.split(updated)
    assert props["topics"] == ["[[AI]]"]


def test_frontmatter_set_scalar_rejects_block_scalar_and_unclosed_and_cr() -> None:
    block = "---\nreview_status: |\n  pending\n---\nBody\n"
    assert frontmatter.set_scalar(block, "review_status", "reviewed") is None

    unclosed = "---\nreview_status: pending\nBody text\n"
    assert frontmatter.set_scalar(unclosed, "review_status", "reviewed") is None

    with pytest.raises(ValueError):
        frontmatter.set_scalar("---\na: b\n---\n", "a", "bad\rval")


# ---------------------------------------------------------------------------
# 2. Procs: DBUS_SESSION_BUS_ADDRESS preserved & case-insensitive extra secrets
# ---------------------------------------------------------------------------
def test_child_env_keeps_dbus_and_strips_custom_secret_case_insensitively(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=/run/user/1000/bus")
    monkeypatch.setenv("MyCustomVar", "super-secret")
    procs.register_secret_env("MYCUSTOMVAR")
    env = procs.child_env()
    assert env["DBUS_SESSION_BUS_ADDRESS"] == "unix:path=/run/user/1000/bus"
    assert "MyCustomVar" not in env


# ---------------------------------------------------------------------------
# 3. Repository ordering & JobManager idempotency key per vault
# ---------------------------------------------------------------------------
def test_jobs_for_source_deterministic_order_and_idempotency_key(tmp_path: Path) -> None:
    repo = Repository(tmp_path / "state.db")
    try:
        ts = "2026-01-01T00:00:00+00:00"
        vault_a = tmp_path / "vault_a"
        vault_b = tmp_path / "vault_b"
        k1 = idempotency_key("youtube", "dQw4w9WgXcQ", vault_a, 0)
        k2 = idempotency_key("youtube", "dQw4w9WgXcQ", vault_b, 0)
        repo.create_job(
            JobRecord(
                job_id="job1",
                idempotency_key=k1,
                platform="youtube",
                video_id="dQw4w9WgXcQ",
                canonical_url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                status=JobStatus.TRANSCRIPT_READY,
                created_at=ts,
                updated_at=ts,
            )
        )
        repo.create_job(
            JobRecord(
                job_id="job2",
                idempotency_key=k2,
                platform="youtube",
                video_id="dQw4w9WgXcQ",
                canonical_url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                status=JobStatus.TRANSCRIPT_READY,
                created_at=ts,
                updated_at=ts,
            )
        )
        jobs = repo.jobs_for_source("youtube", "dQw4w9WgXcQ")
        assert [j.job_id for j in jobs] == ["job2", "job1"]
        assert repo.find_reusable_job(k1) is not None
        assert repo.find_reusable_job(k1).job_id == "job1"  # type: ignore[union-attr]
        other_key = idempotency_key("youtube", "dQw4w9WgXcQ", tmp_path, 0)
        assert repo.find_reusable_job(other_key) is None
    finally:
        repo.close()


# ---------------------------------------------------------------------------
# 4. yt-dlp --max-filesize skip on exit 0 -> LIMIT_EXCEEDED
# ---------------------------------------------------------------------------
async def test_ytdlp_max_filesize_exit_zero_raises_limit_exceeded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    extractor = YtDlpExtractor(Settings())

    async def fake_run(*args: object, **kwargs: object) -> CommandResult:
        return CommandResult(
            0,
            b"[download] File is larger than max-filesize (100.00MiB). Aborting.\n",
            b"",
        )

    monkeypatch.setattr("video_knowledge_mcp.video.extractor.run_command", fake_run)
    ref = VideoRef(
        platform="youtube",
        video_id="dQw4w9WgXcQ",
        canonical_url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
    )
    with pytest.raises(VideoKnowledgeError) as exc:
        await extractor.download_audio(ref, tmp_path / "dl")
    assert exc.value.code == ErrorCode.LIMIT_EXCEEDED


# ---------------------------------------------------------------------------
# 5. Web URL raw query preservation & obfuscated IP rejection
# ---------------------------------------------------------------------------
def test_normalize_web_url_preserves_presigned_query_encoding() -> None:
    raw = (
        "https://cdn.example.com/file.pdf?"
        "X-Amz-Signature=ab%2Fcd%20ef&flag&utm_source=newsletter"
    )
    assert normalize_web_url(raw, ("youtube.com",)) == (
        "https://cdn.example.com/file.pdf?X-Amz-Signature=ab%2Fcd%20ef&flag"
    )


@pytest.mark.parametrize(
    "url",
    [
        "http://2130706433/secret",
        "http://0x7f000001/secret",
        "http://0177.0.0.1/secret",
        "http://127.1/secret",
    ],
)
def test_validate_public_url_rejects_obfuscated_ips(url: str) -> None:
    with pytest.raises(VideoKnowledgeError) as exc:
        validate_public_url(url)
    assert exc.value.code == ErrorCode.DOMAIN_NOT_ALLOWED


# ---------------------------------------------------------------------------
# 6. WebFetcher: gzip bomb, HTML <meta charset>, borrowed transport not closed
# ---------------------------------------------------------------------------
async def test_web_fetcher_bounds_streaming_gzip_decompression_and_keeps_transport() -> None:
    bomb = gzip.compress(b"A" * (2 * 1024 * 1024))

    class ChunkedStream(httpx2.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield bomb

    class CountingTransport(httpx2.AsyncBaseTransport):
        def __init__(self) -> None:
            self.closed = False

        async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
            return httpx2.Response(
                200,
                headers={
                    "content-type": "text/html",
                    "content-encoding": "gzip",
                },
                stream=ChunkedStream(),
            )

        async def aclose(self) -> None:
            self.closed = True

    transport = CountingTransport()

    async def public_dns(_host: str) -> list[str]:
        return ["93.184.216.34"]

    fetcher = WebFetcher(WebSettings(max_page_mb=1), resolver=public_dns, transport=transport)
    with pytest.raises(VideoKnowledgeError) as exc:
        await fetcher.fetch("https://example.com/bomb")
    assert exc.value.code == ErrorCode.LIMIT_EXCEEDED
    assert transport.closed is False


async def test_web_fetcher_sniffs_html_meta_charset() -> None:
    raw_html = (
        b'<html><head><meta charset="iso-8859-1"></head>'
        b"<body>Caf\xe9 con leche</body></html>"
    )

    def handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, headers={"content-type": "text/html"}, content=raw_html)

    async def public_dns(_host: str) -> list[str]:
        return ["93.184.216.34"]

    fetcher = WebFetcher(
        WebSettings(), resolver=public_dns, transport=httpx2.MockTransport(handler)
    )
    page = await fetcher.fetch("https://example.com/latin1")
    assert "Café con leche" in page.html


# ---------------------------------------------------------------------------
# 7. Doctor _version non-zero exit & PDF CRLF + extract_file disabled guard
# ---------------------------------------------------------------------------
async def test_doctor_version_rejects_nonzero_exit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(doctor, "which", lambda _b: "/usr/bin/fake")

    async def fake_run(*args: object, **kwargs: object) -> CommandResult:
        return CommandResult(127, b"", b"env: node: No such file or directory\n")

    monkeypatch.setattr(doctor, "run_command", fake_run)
    assert await doctor._version("defuddle", "--version") is None


def test_pdf_text_blocks_handles_windows_crlf() -> None:
    blocks = text_blocks("First paragraph.\r\n\r\nSecond paragraph.\r\n\r\n3\r\n")
    assert blocks == ["First paragraph.", "Second paragraph."]


async def test_extract_file_respects_web_disabled(tmp_path: Path) -> None:
    settings = Settings()
    settings.web.enabled = False
    repo = Repository(tmp_path / "state.db")
    try:
        service = WebPageService(
            settings, repo, WebFetcher(settings.web), DefuddleExtractor(settings.web)
        )
        with pytest.raises(VideoKnowledgeError) as exc:
            await service.extract_file(str(tmp_path / "doc.pdf"))
        assert exc.value.code == ErrorCode.UNSUPPORTED_CONTENT
    finally:
        repo.close()


# ---------------------------------------------------------------------------
# 8. Caption formats, WhisperCpp, X Article, Logging redaction, Pagination
# ---------------------------------------------------------------------------
def test_caption_formats_json3_preserves_angle_brackets_and_srt_ws_separator() -> None:
    raw_json3 = (
        '\ufeff{"events":[{"tStartMs":-500,"dDurationMs":1000,'
        '"segs":[{"utf8":"Use List<str> in Python"}]}]}'
    )
    segs = parse_json3(raw_json3)
    assert len(segs) == 1
    assert segs[0].text == "Use List<str> in Python"
    assert segs[0].start == 0.0

    raw_srt = (
        "\ufeff1\r\n00:00:01,000 --> 00:00:02,000\r\nFirst line\r\n"
        "   \r\n2\r\n00:00:03,000 --> 00:00:04,000\r\nSecond line\r\n"
    )
    srt_segs = parse_srt(raw_srt)
    assert [s.text for s in srt_segs] == ["First line", "Second line"]


def test_parse_whisper_json_clamps_negative_offsets() -> None:
    raw = (
        '{"result":{"language":"en"},'
        '"transcription":[{"offsets":{"from":-200,"to":1500},"text":"Hello"}]}'
    )
    segs, lang = parse_whisper_json(raw)
    assert lang == "en"
    assert segs[0].start == 0.0
    assert segs[0].end == 1.5


def test_x_article_validates_screen_name_and_merges_code_blocks() -> None:
    parsed = parse_article(
        {
            "tweet": {
                "id": "123",
                "author": {"name": "Alice", "screen_name": "bad/user?x=1"},
                "article": {"title": "T", "content": {"blocks": []}},
            }
        }
    )
    assert parsed is not None
    assert parsed.canonical_url == ""

    md = article_markdown(
        {
            "blocks": [
                {"type": "code-block", "text": "x = 1"},
                {"type": "code-block", "text": "y = 2"},
                {"type": "unstyled", "text": "Done"},
            ],
            "entityMap": [{"key": None, "value": {"type": "LINK", "data": "not-a-dict"}}],
        }
    )
    assert md == "```\nx = 1\ny = 2\n```\n\nDone"


def test_logging_redacts_json_api_key_and_query_params() -> None:
    redactor = RedactingFilter()
    msg = '{"api_key": "secret_value"} https://api.example.com?API_KEY=xyz&access_token=abc'
    out = redactor.redact(msg)
    assert "secret_value" not in out
    assert "xyz" not in out
    assert "abc" not in out


def test_transcript_page_rejects_nonzero_offset_on_empty_and_splits_oversized_block() -> None:
    record = JobRecord(
        job_id="j1",
        idempotency_key="k1",
        platform="web",
        video_id="v1",
        canonical_url="https://example.com",
        status=JobStatus.TRANSCRIPT_READY,
        created_at="2026-01-01T00:00:00+00:00",
        updated_at="2026-01-01T00:00:00+00:00",
    )
    empty = TranscriptResult(segments=[], method="extraction", provider="defuddle")
    with pytest.raises(VideoKnowledgeError):
        _page(record, empty, offset=1, limit=None, budget=1000)

    huge = TranscriptResult(
        segments=[TranscriptSegment(start=0, text="word " * 400)],
        method="extraction",
        provider="defuddle",
    )
    first = _page(record, huge, offset=0, limit=None, budget=200)
    assert len(first.text) <= 200
    assert first.complete is False
    assert first.next_offset is not None


# ---------------------------------------------------------------------------
# 9. GraphService: change_ids=[], include_links with relation_types, Index exact path
# ---------------------------------------------------------------------------
async def test_graph_apply_empty_change_ids_and_exact_path_resolution(tmp_path: Path) -> None:
    vault_dir = tmp_path / "vault"
    vault_dir.mkdir()
    (vault_dir / "Articles").mkdir()
    (vault_dir / "Archive" / "Articles").mkdir(parents=True)
    (vault_dir / "Articles" / "Foo.md").write_text("---\ntype: video-article\n---\n# Foo\n")
    (vault_dir / "Archive" / "Articles" / "Foo.md").write_text("---\ntype: note\n---\n# Old Foo\n")

    vault = FilesystemVault(vault_dir, tmp_path / "locks", [])
    index = VaultIndex(vault)
    index.refresh()
    resolved = index.resolve_link("Articles/Foo")
    assert resolved is not None
    assert resolved.path == "Articles/Foo.md"

    repo = Repository(tmp_path / "state.db")
    try:
        graph = GraphService(Settings(), vault, index, repo)
        proposal = Proposal(
            proposal_id="prop_empty",
            source_path="Articles/Foo.md",
            status="pending",
            changes=[
                GraphChange(
                    change_id="chg_1",
                    kind="relation",
                    note_path="Articles/Foo.md",
                    heading="Relaciones con el vault",
                    line="- `extends` [[Archive/Articles/Foo]] — test",
                    dedupe_target="Archive/Articles/Foo",
                    relation_type="extends",
                    justification="test",
                )
            ],
        )
        graph._save(proposal)
        after = await graph.apply("prop_empty", approved=True, change_ids=[])
        assert after.changes[0].status == "pending"
    finally:
        repo.close()


# ---------------------------------------------------------------------------
# 10. Transcript rendering neutralizes Templater/Dataview/HTML & validates language
# ---------------------------------------------------------------------------
def test_render_transcript_neutralizes_active_syntax(tmp_path: Path) -> None:
    vault_dir = tmp_path / "vault"
    vault_dir.mkdir()
    settings = Settings()
    settings.vault.path = vault_dir
    vault = FilesystemVault(vault_dir, tmp_path / "locks", [])
    index = VaultIndex(vault)
    repo = Repository(tmp_path / "state.db")
    try:
        graph = GraphService(settings, vault, index, repo)
        search = SearchEngine(index)
        topics = TopicService(settings, vault, index, search)
        jobs = SimpleNamespace(
            jobs_for_source=lambda *a: [],
            record_result=lambda *a: None,
        )
        service = ArticleService(
            settings,
            vault,
            index,
            jobs,  # type: ignore[arg-type]
            graph,
            topics,
        )
        meta = VideoMetadata(
            platform="youtube",
            video_id="dQw4w9WgXcQ",
            canonical_url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            title="Bad <% tp.file.title %> <script>alert(1)</script>",
        )
        transcript = TranscriptResult(
            segments=[TranscriptSegment(start=0, text="`= this.file.name` <% evil %>")],
            language="not a valid lang!",
            method="captions",
            provider="captions",
        )
        draft = ArticleDraft(
            job_id="j1",
            title="Demo",
            body="## A\n\nBody\n\n## B\n\nMore",
            summary="Summary text here.",
            topics=[],
            concepts=[],
            relations=[],
            draft_model="m",
        )
        rendered = service.render_transcript(meta, transcript, "abc", "[[Demo]]", draft)
        props, body, _ = frontmatter.split(rendered)
        assert "<script>" not in body
        assert "<%" not in body
        assert "`= " not in body
        assert props.get("language") is None
    finally:
        repo.close()


# ---------------------------------------------------------------------------
# 11. Settings: whitespace-only VIDEO_KNOWLEDGE_VAULT_PATH does not clobber TOML
# ---------------------------------------------------------------------------
def test_whitespace_vault_env_does_not_override_toml(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = tmp_path / "config.toml"
    cfg.write_text(f'[vault]\npath = "{tmp_path.as_posix()}"\n', encoding="utf-8")
    monkeypatch.setenv("VIDEO_KNOWLEDGE_VAULT_PATH", "   ")
    assert load_settings(cfg).vault.path == tmp_path


# ---------------------------------------------------------------------------
# 12. Gemini YouTube URL _Truncated halves window
# ---------------------------------------------------------------------------
async def test_gemini_url_truncation_splits_window(tmp_path: Path) -> None:
    settings = Settings()
    settings.providers.gemini.chunk_seconds = 300
    provider = GeminiTranscriptionProvider(settings, media=SimpleNamespace())  # type: ignore[arg-type]
    calls: list[tuple[float, float]] = []

    async def fake_generate(
        _client: object,
        _parts: object,
        *,
        offset: float,
        length: float,
        language: str | None,
        include_speakers: bool,
    ) -> tuple[list[TranscriptSegment], str | None]:
        calls.append((offset, length))
        if length > 150:
            from video_knowledge_mcp.transcription.gemini import _Truncated

            raise _Truncated()
        return [TranscriptSegment(start=offset, text=f"seg-{int(offset)}")], "en"

    provider._generate = fake_generate  # type: ignore[method-assign]
    ref = VideoRef(
        platform="youtube",
        video_id="dQw4w9WgXcQ",
        canonical_url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
    )
    meta = VideoMetadata(
        platform="youtube",
        video_id="dQw4w9WgXcQ",
        canonical_url=ref.canonical_url,
        title="Demo",
        duration_seconds=300,
    )
    from video_knowledge_mcp.transcription.base import MediaAsset

    asset = MediaAsset(ref=ref, metadata=meta, work_dir=tmp_path)
    segs, lang = await provider._transcribe_url(object(), asset, None, False)
    assert lang == "en"
    assert [s.text for s in segs] == ["seg-0", "seg-150"]
    assert calls == [(0.0, 300.0), (0.0, 150.0), (150.0, 150.0)]


# Unused import guard check: keep JobManager referenced for type/module import sanity
assert JobManager is not None
