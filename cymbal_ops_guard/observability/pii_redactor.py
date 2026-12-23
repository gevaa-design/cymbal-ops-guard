"""Active PII and secret redaction engine for Cymbal Ops Guard.

Every log line, OpenTelemetry span attribute, and long-term memory entry passes
through this redactor before emission or persistence so sensitive tokens,
personal identifiers, and credentials never leak into telemetry backends.
"""

from __future__ import annotations

import re
from typing import Any

# Ordered from most specific secret patterns to general PII patterns.
_REDACTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "[REDACTED_GCP_API_KEY]",
        re.compile(r"\bAIza[0-9A-Za-z_\-]{20,}\b"),
    ),
    (
        "[REDACTED_SECRET_KEY]",
        re.compile(r"\b(?:sk|ghp|gho|glpat|xoxb|xoxp)-[0-9A-Za-z_\-]{12,}\b"),
    ),
    (
        "Bearer [REDACTED_TOKEN]",
        re.compile(r"\bBearer\s+[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE),
    ),
    (
        "[REDACTED_SSN]",
        re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
    ),
    (
        "[REDACTED_CREDIT_CARD]",
        re.compile(r"\b(?:\d{4}[-\s]?){3}\d{4}\b"),
    ),
    (
        "[REDACTED_EMAIL]",
        re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b"),
    ),
    (
        "[REDACTED_PHONE]",
        re.compile(
            r"(?<!\w)(?:\+?1[-.\s]?)?\(?\d{3}\)?[-.\s]\d{3}[-.\s]\d{4}(?!\w)"
        ),
    ),
    (
        "[REDACTED_IPV4]",
        re.compile(
            r"\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b"
        ),
    ),
)

_SENSITIVE_KEY_FRAGMENTS: tuple[str, ...] = (
    "api_key",
    "apikey",
    "secret",
    "password",
    "passwd",
    "token",
    "authorization",
    "credential",
    "ssn",
    "credit_card",
)


def redact_text(text: str) -> str:
    """Scrubs PII and credential patterns from a string.

    Args:
        text: Arbitrary text prior to logging, tracing, or persistence.

    Returns:
        A redacted string with deterministic placeholder markers.
    """
    if not isinstance(text, str) or not text:
        return text

    redacted = text
    for replacement, pattern in _REDACTION_PATTERNS:
        redacted = pattern.sub(replacement, redacted)
    return redacted


def _is_sensitive_key(key: str) -> bool:
    lowered = key.lower()
    return any(fragment in lowered for fragment in _SENSITIVE_KEY_FRAGMENTS)


def redact_value(value: Any, *, key_name: str | None = None) -> Any:
    """Recursively redacts PII and secrets inside arbitrary JSON-like payloads.

    Args:
        value: String, mapping, list, tuple, or scalar to sanitize.
        key_name: Optional enclosing dictionary key used to mask secret fields.

    Returns:
        A sanitized copy safe for structured logs, OTel spans, and memory stores.
    """
    if key_name and _is_sensitive_key(key_name):
        return "[REDACTED_SECRET_FIELD]"

    if isinstance(value, str):
        return redact_text(value)

    if isinstance(value, dict):
        return {
            str(k): redact_value(v, key_name=str(k))
            for k, v in value.items()
        }

    if isinstance(value, list):
        return [redact_value(item) for item in value]

    if isinstance(value, tuple):
        return tuple(redact_value(item) for item in value)

    return value


def contains_pii_or_secret(text: str) -> bool:
    """Returns True if text contains any unredacted PII or secret pattern."""
    if not isinstance(text, str) or not text:
        return False
    return any(pattern.search(text) for _, pattern in _REDACTION_PATTERNS)
