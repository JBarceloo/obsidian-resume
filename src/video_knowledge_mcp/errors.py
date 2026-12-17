"""Structured, model-safe errors.

Every failure that reaches an MCP client is a :class:`VideoKnowledgeError` with a
stable code, a human-readable message, a recommended recovery and the pipeline
stage that failed. Messages never contain secrets, cookies or stack traces.
"""

from __future__ import annotations

import json
from enum import StrEnum
from typing import Any


class ErrorCode(StrEnum):
    INVALID_URL = "invalid_url"
    DOMAIN_NOT_ALLOWED = "domain_not_allowed"
    UNSUPPORTED_CONTENT = "unsupported_content"
    VIDEO_UNAVAILABLE = "video_unavailable"
    PAGE_UNAVAILABLE = "page_unavailable"
    EXTRACTION_FAILED = "extraction_failed"
    LIMIT_EXCEEDED = "limit_exceeded"
    NO_CAPTIONS = "no_captions"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    PROVIDER_FAILED = "provider_failed"
    TRANSCRIPTION_FAILED = "transcription_failed"
    JOB_NOT_FOUND = "job_not_found"
    JOB_NOT_READY = "job_not_ready"
    TRANSCRIPT_NOT_FOUND = "transcript_not_found"
    VAULT_NOT_CONFIGURED = "vault_not_configured"
    PATH_REJECTED = "path_rejected"
    NOTE_NOT_FOUND = "note_not_found"
    NOTE_EXISTS = "note_exists"
    CONFLICT = "conflict"
    DUPLICATE_DETECTED = "duplicate_detected"
    PROPOSAL_NOT_FOUND = "proposal_not_found"
    VALIDATION_ERROR = "validation_error"
    TIMEOUT = "timeout"
    INTERRUPTED = "interrupted"
    DEPENDENCY_MISSING = "dependency_missing"
    INTERNAL_ERROR = "internal_error"


class Stage(StrEnum):
    """Pipeline stage, used to tell the user exactly where a failure happened."""

    INPUT = "input"
    ACCESS = "access"
    EXTRACTION = "extraction"
    PROVIDER = "provider"
    TRANSCRIPTION = "transcription"
    WRITING = "writing"
    KNOWLEDGE = "knowledge"
    CONFIGURATION = "configuration"
    INTERNAL = "internal"


class VideoKnowledgeError(Exception):
    """Base class for every expected failure."""

    def __init__(
        self,
        code: ErrorCode,
        message: str,
        *,
        recovery: str | None = None,
        stage: Stage = Stage.INTERNAL,
        retryable: bool = False,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.recovery = recovery
        self.stage = stage
        self.retryable = retryable
        self.details = details or {}

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "code": self.code.value,
            "message": self.message,
            "stage": self.stage.value,
            "retryable": self.retryable,
        }
        if self.recovery:
            payload["recovery"] = self.recovery
        if self.details:
            payload["details"] = self.details
        return payload

    def to_json(self) -> str:
        return json.dumps({"error": self.to_dict()}, ensure_ascii=False)

    def __str__(self) -> str:
        return f"[{self.code.value}] {self.message}"


def input_error(
    message: str, *, recovery: str | None = None, **details: Any
) -> VideoKnowledgeError:
    return VideoKnowledgeError(
        ErrorCode.VALIDATION_ERROR,
        message,
        recovery=recovery,
        stage=Stage.INPUT,
        details=details or None,
    )
