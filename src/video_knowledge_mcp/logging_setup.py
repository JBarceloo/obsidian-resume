"""Logging to stderr (stdout belongs to the MCP stdio transport) with redaction."""

from __future__ import annotations

import contextlib
import logging
import re
import sys

_REDACTIONS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(r"(?i)(authorization)(\s*[=:]\s*)[^\n]+"),
        r"\1\2***",
    ),
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=\-]{8,}"), "Bearer ***"),
    (
        re.compile(
            r"""(?i)(["']?(?:api[_-]?key|token|secret|password)["']?\s*[=:]\s*)"""
            r"""(?:["'][^"'\n]*["']|\S+)"""
        ),
        r"\1***",
    ),
    (re.compile(r"AIza[0-9A-Za-z_\-]{20,}"), "***"),
    (re.compile(r"(?i)(cookie|set-cookie)(\s*[=:]\s*)[^\n]+"), r"\1\2***"),
    (
        re.compile(r"(?i)([?&](?:key|api[_-]?key|sig|signature|token|access_token)=)[^&\s]+"),
        r"\1***",
    ),
]


class RedactingFilter(logging.Filter):
    """Masks secrets that could slip into log messages (keys, cookies, signed URLs)."""

    def __init__(self, extra_secrets: list[str] | None = None) -> None:
        super().__init__()
        self._literals = [s for s in (extra_secrets or []) if len(s) >= 8]

    def add_secret(self, value: str | None) -> None:
        if value and len(value) >= 8 and value not in self._literals:
            self._literals.append(value)

    def redact(self, text: str) -> str:
        for literal in self._literals:
            text = text.replace(literal, "***")
        for pattern, replacement in _REDACTIONS:
            text = pattern.sub(replacement, text)
        return text

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        redacted = self.redact(message)
        if redacted != message:
            record.msg = redacted
            record.args = None
        return True


class RedactingFormatter(logging.Formatter):
    """Redacts the whole formatted record, including tracebacks and stack info."""

    def __init__(self, fmt: str, redactor: RedactingFilter) -> None:
        super().__init__(fmt)
        self._redactor = redactor

    def format(self, record: logging.LogRecord) -> str:
        return self._redactor.redact(super().format(record))


_FILTER = RedactingFilter()


def redaction_filter() -> RedactingFilter:
    return _FILTER


def configure_logging(level: str = "INFO") -> None:
    root = logging.getLogger()
    for handler in list(root.handlers):
        root.removeHandler(handler)
    # A Windows console or pipe may use a legacy code page: escape what it cannot
    # encode instead of failing to log the line.
    reconfigure = getattr(sys.stderr, "reconfigure", None)
    if reconfigure is not None:
        with contextlib.suppress(ValueError, OSError):
            reconfigure(errors="backslashreplace")
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(
        RedactingFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s", _FILTER)
    )
    handler.addFilter(_FILTER)
    root.addHandler(handler)
    root.setLevel(level)
    # Third-party clients are chatty at INFO and may log request URLs.
    for noisy in ("httpx", "httpcore", "google_genai", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
