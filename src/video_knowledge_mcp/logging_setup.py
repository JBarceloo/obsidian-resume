"""Logging to stderr (stdout belongs to the MCP stdio transport) with redaction."""

from __future__ import annotations

import logging
import re
import sys

_REDACTIONS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(r"(?i)(api[_-]?key|token|secret|password|authorization)(\s*[=:]\s*)\S+"),
        r"\1\2***",
    ),
    (re.compile(r"AIza[0-9A-Za-z_\-]{20,}"), "***"),
    (re.compile(r"(?i)(cookie|set-cookie)(\s*[=:]\s*)[^\n]+"), r"\1\2***"),
    (re.compile(r"([?&](?:key|sig|signature|token)=)[^&\s]+"), r"\1***"),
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


_FILTER = RedactingFilter()


def redaction_filter() -> RedactingFilter:
    return _FILTER


def configure_logging(level: str = "INFO") -> None:
    root = logging.getLogger()
    for handler in list(root.handlers):
        root.removeHandler(handler)
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    handler.addFilter(_FILTER)
    root.addHandler(handler)
    root.setLevel(level)
    # Third-party clients are chatty at INFO and may log request URLs.
    for noisy in ("httpx", "httpcore", "google_genai", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
