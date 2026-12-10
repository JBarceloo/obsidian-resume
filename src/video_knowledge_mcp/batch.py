"""Several sources at once: start every job up front, write the articles one by one.

Videos start background transcription jobs; web pages and X Articles are
extracted right away (they are quick). A source that already has an article is
reported and not started again. One failing URL never stops the others.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from .errors import VideoKnowledgeError
from .jobs.repository import JobRecord
from .video.url_parser import parse_video_url

if TYPE_CHECKING:
    from .container import AppContainer

MAX_BATCH_URLS = 10

Kind = Literal["video", "web", "unknown"]


@dataclass
class BatchItem:
    url: str
    kind: Kind
    status: str  # a job status, "existing" or "error"
    job_id: str | None = None
    title: str | None = None
    existing_article: dict[str, str] | None = None
    error: dict[str, Any] | None = None


@dataclass
class BatchOutcome:
    items: list[BatchItem] = field(default_factory=list)

    @property
    def counts(self) -> dict[str, int]:
        counts = {"started": 0, "existing": 0, "error": 0}
        for item in self.items:
            key = item.status if item.status in ("existing", "error") else "started"
            counts[key] += 1
        return counts


async def start_batch(
    app: AppContainer, urls: list[str], *, strategy: str | None = None
) -> BatchOutcome:
    outcome = BatchOutcome()
    for url in dict.fromkeys(u.strip() for u in urls if u.strip()):
        kind = _kind(app, url)
        try:
            outcome.items.append(await _start_one(app, url, kind, strategy))
        except VideoKnowledgeError as exc:
            outcome.items.append(
                BatchItem(
                    url=url,
                    kind=kind,
                    status="error",
                    error={
                        "code": exc.code.value,
                        "message": exc.message,
                        "recovery": exc.recovery,
                    },
                )
            )
    return outcome


def _kind(app: AppContainer, url: str) -> Kind:
    try:
        ref = parse_video_url(url, app.allowed_domains)
    except VideoKnowledgeError:
        return "web" if url.lower().startswith(("http://", "https://")) else "unknown"
    return "video" if ref else "unknown"


async def _start_one(app: AppContainer, url: str, kind: Kind, strategy: str | None) -> BatchItem:
    if kind == "video":
        ref = parse_video_url(url, app.allowed_domains)
        if ref.platform == "x":
            article = await _try_x_article(app, url)
            if article is not None:
                return article
        existing = await app.find_existing_article(ref.platform, ref.video_id)
        if existing:
            return BatchItem(url, "video", "existing", existing_article=existing)
        record, _ = await app.jobs.start(url, strategy=strategy)
        return _item(app, url, "video", record)
    record, _ = await app.web.extract(url)
    existing = await app.find_existing_article(record.platform, record.video_id)
    if existing:
        return BatchItem(
            url,
            "web",
            "existing",
            job_id=record.job_id,
            title=record.title,
            existing_article=existing,
        )
    return _item(app, url, "web", record)


async def _try_x_article(app: AppContainer, url: str) -> BatchItem | None:
    """An X post that is an article becomes a web job; any other post is a video.

    If the article service fails or is unreachable, the post goes the video way,
    whose own errors are then reported.
    """
    try:
        record, _ = await app.web.extract(url)
    except VideoKnowledgeError:
        return None
    existing = await app.find_existing_article(record.platform, record.video_id)
    if existing:
        return BatchItem(
            url,
            "web",
            "existing",
            job_id=record.job_id,
            title=record.title,
            existing_article=existing,
        )
    return _item(app, url, "web", record)


def _item(app: AppContainer, url: str, kind: Kind, record: JobRecord) -> BatchItem:
    return BatchItem(
        url=url, kind=kind, status=record.status.value, job_id=record.job_id, title=record.title
    )
