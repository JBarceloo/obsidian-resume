"""SQLite persistence for jobs, transcripts and graph proposals (outside the vault)."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from ..errors import ErrorCode
from ..models import JobStatus, TranscriptResult, TranscriptSegment

_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    job_id TEXT PRIMARY KEY,
    idempotency_key TEXT NOT NULL,
    platform TEXT NOT NULL,
    video_id TEXT NOT NULL,
    canonical_url TEXT NOT NULL,
    title TEXT,
    status TEXT NOT NULL,
    progress REAL NOT NULL DEFAULT 0,
    stage_message TEXT,
    strategy TEXT,
    language TEXT,
    provider TEXT,
    attempts TEXT NOT NULL DEFAULT '[]',
    error TEXT,
    metadata TEXT,
    media TEXT,
    result TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS jobs_key ON jobs (idempotency_key);
CREATE INDEX IF NOT EXISTS jobs_source ON jobs (platform, video_id);
CREATE TABLE IF NOT EXISTS transcripts (
    job_id TEXT PRIMARY KEY REFERENCES jobs (job_id) ON DELETE CASCADE,
    platform TEXT NOT NULL,
    video_id TEXT NOT NULL,
    language TEXT,
    method TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT,
    captions_kind TEXT,
    source_format TEXT,
    notes TEXT NOT NULL DEFAULT '[]',
    segments TEXT NOT NULL,
    text_hash TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS transcripts_source ON transcripts (platform, video_id);
CREATE TABLE IF NOT EXISTS proposals (
    proposal_id TEXT PRIMARY KEY,
    source_path TEXT NOT NULL,
    status TEXT NOT NULL,
    changes TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""

_JSON_FIELDS = {"attempts", "error", "metadata", "media", "result"}


def now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


class JobRecord(BaseModel):
    job_id: str
    idempotency_key: str
    platform: str
    video_id: str
    canonical_url: str
    title: str | None = None
    status: JobStatus
    progress: float = 0.0
    stage_message: str | None = None
    strategy: str | None = None
    language: str | None = None
    provider: str | None = None
    attempts: list[dict[str, Any]] = Field(default_factory=list)
    error: dict[str, Any] | None = None
    metadata: dict[str, Any] | None = None
    media: dict[str, Any] | None = None
    result: dict[str, Any] | None = None
    created_at: str
    updated_at: str


class Repository:
    """Thread-safe, synchronous SQLite access (operations are tiny and local)."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        # busy_timeout first: switching to WAL needs a lock that other processes may hold.
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.executescript(_SCHEMA)
        path.chmod(0o600)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ------------------------------------------------------------------ jobs
    def create_job(self, record: JobRecord) -> JobRecord:
        data = self._serialize(record.model_dump(mode="json"))
        columns = ", ".join(data)
        placeholders = ", ".join("?" for _ in data)
        with self._lock:
            self._conn.execute(
                f"INSERT INTO jobs ({columns}) VALUES ({placeholders})",  # noqa: S608
                list(data.values()),
            )
        return record

    def update_job(self, job_id: str, **fields: Any) -> JobRecord:
        fields["updated_at"] = now_iso()
        if isinstance(fields.get("status"), JobStatus):
            fields["status"] = fields["status"].value
        data = self._serialize(fields)
        assignments = ", ".join(f"{key} = ?" for key in data)
        with self._lock:
            self._conn.execute(
                f"UPDATE jobs SET {assignments} WHERE job_id = ?",  # noqa: S608
                [*data.values(), job_id],
            )
        record = self.get_job(job_id)
        if record is None:
            raise KeyError(job_id)
        return record

    def get_job(self, job_id: str) -> JobRecord | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        return self._job(row) if row else None

    def find_reusable_job(self, idempotency_key: str) -> JobRecord | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM jobs WHERE idempotency_key = ? AND status != ? "
                "ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (idempotency_key, JobStatus.FAILED.value),
            ).fetchone()
        return self._job(row) if row else None

    def jobs_for_source(self, platform: str, video_id: str) -> list[JobRecord]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM jobs WHERE platform = ? AND video_id = ? "
                "ORDER BY created_at DESC, rowid DESC",
                (platform, video_id),
            ).fetchall()
        return [self._job(row) for row in rows]

    def active_job_ids(self) -> set[str]:
        """IDs of jobs that are still in flight (including in sibling processes)."""
        active = tuple(
            s.value for s in JobStatus if not (s.is_terminal or s.has_transcript)
        )
        placeholders = ",".join("?" for _ in active)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT job_id FROM jobs WHERE status IN ({placeholders})",  # noqa: S608
                active,
            ).fetchall()
        return {row["job_id"] for row in rows}

    def mark_interrupted(self) -> list[str]:
        """Fail jobs left running by a previous process (they cannot resume)."""
        running = [
            s.value
            for s in JobStatus
            if not s.is_terminal and not s.has_transcript and s != JobStatus.ARTICLE_PENDING
        ]
        error = json.dumps(
            {
                "code": ErrorCode.INTERRUPTED.value,
                "message": "The MCP server stopped while this job was running.",
                "stage": "internal",
                "retryable": True,
                "recovery": "Call start_transcription again with the same URL.",
            }
        )
        with self._lock:
            rows = self._conn.execute(
                f"SELECT job_id FROM jobs WHERE status IN ({','.join('?' for _ in running)})",  # noqa: S608
                running,
            ).fetchall()
            ids = [row["job_id"] for row in rows]
            for job_id in ids:
                self._conn.execute(
                    "UPDATE jobs SET status = ?, error = ?, updated_at = ? WHERE job_id = ?",
                    (JobStatus.FAILED.value, error, now_iso(), job_id),
                )
        return ids

    def purge_failed(self, older_than_days: int) -> int:
        cutoff = (datetime.now(UTC) - timedelta(days=older_than_days)).isoformat()
        with self._lock:
            cursor = self._conn.execute(
                "DELETE FROM jobs WHERE status = ? AND updated_at < ?",
                (JobStatus.FAILED.value, cutoff),
            )
        return cursor.rowcount

    # ----------------------------------------------------------- transcripts
    def save_transcript(
        self, job_id: str, platform: str, video_id: str, result: TranscriptResult
    ) -> str:
        segments = json.dumps([s.model_dump() for s in result.segments], ensure_ascii=False)
        text_hash = hashlib.sha256(result.text.encode("utf-8")).hexdigest()
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO transcripts (job_id, platform, video_id, language, "
                "method, provider, model, captions_kind, source_format, notes, segments, "
                "text_hash, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    job_id,
                    platform,
                    video_id,
                    result.language,
                    result.method,
                    result.provider,
                    result.model,
                    result.captions_kind,
                    result.source_format,
                    json.dumps(result.notes, ensure_ascii=False),
                    segments,
                    text_hash,
                    now_iso(),
                ),
            )
        return text_hash

    def get_transcript(self, job_id: str) -> tuple[TranscriptResult, str] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM transcripts WHERE job_id = ?", (job_id,)
            ).fetchone()
        return self._transcript(row) if row else None

    def latest_transcript_job(self, platform: str | None, video_id: str) -> str | None:
        query = "SELECT job_id FROM transcripts WHERE video_id = ?"
        params: list[Any] = [video_id]
        if platform:
            query += " AND platform = ?"
            params.append(platform)
        query += " ORDER BY created_at DESC, rowid DESC LIMIT 1"
        with self._lock:
            row = self._conn.execute(query, params).fetchone()
        return row["job_id"] if row else None

    def transcript_hashes(self, platform: str, video_id: str) -> list[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT text_hash FROM transcripts WHERE platform = ? AND video_id = ?",
                (platform, video_id),
            ).fetchall()
        return [row["text_hash"] for row in rows]

    # ------------------------------------------------------------- proposals
    def save_proposal(
        self, proposal_id: str, source_path: str, status: str, changes: list[dict[str, Any]]
    ) -> None:
        timestamp = now_iso()
        with self._lock:
            self._conn.execute(
                "INSERT INTO proposals (proposal_id, source_path, status, changes, created_at, "
                "updated_at) VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(proposal_id) DO UPDATE SET "
                "status = excluded.status, changes = excluded.changes, "
                "updated_at = excluded.updated_at",
                (
                    proposal_id,
                    source_path,
                    status,
                    json.dumps(changes, ensure_ascii=False),
                    timestamp,
                    timestamp,
                ),
            )

    def get_proposal(self, proposal_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM proposals WHERE proposal_id = ?", (proposal_id,)
            ).fetchone()
        return self._proposal(row) if row else None

    def list_proposals(
        self, status: str | None = None, source_path: str | None = None
    ) -> list[dict[str, Any]]:
        query = "SELECT * FROM proposals WHERE 1 = 1"
        params: list[Any] = []
        if status:
            query += " AND status = ?"
            params.append(status)
        if source_path:
            query += " AND source_path = ?"
            params.append(source_path)
        query += " ORDER BY created_at DESC"
        with self._lock:
            rows = self._conn.execute(query, params).fetchall()
        return [self._proposal(row) for row in rows]

    # --------------------------------------------------------------- helpers
    @staticmethod
    def _serialize(data: dict[str, Any]) -> dict[str, Any]:
        return {
            key: json.dumps(value, ensure_ascii=False)
            if key in _JSON_FIELDS and value is not None
            else value
            for key, value in data.items()
        }

    @staticmethod
    def _job(row: sqlite3.Row) -> JobRecord:
        data = dict(row)
        for key in _JSON_FIELDS:
            if data.get(key) is not None:
                data[key] = json.loads(data[key])
        data["attempts"] = data.get("attempts") or []
        return JobRecord.model_validate(data)

    @staticmethod
    def _transcript(row: sqlite3.Row) -> tuple[TranscriptResult, str]:
        result = TranscriptResult(
            segments=[TranscriptSegment.model_validate(s) for s in json.loads(row["segments"])],
            language=row["language"],
            method=row["method"],
            provider=row["provider"],
            model=row["model"],
            captions_kind=row["captions_kind"],
            source_format=row["source_format"],
            notes=json.loads(row["notes"] or "[]"),
        )
        return result, row["text_hash"]

    @staticmethod
    def _proposal(row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        data["changes"] = json.loads(data["changes"])
        return data
