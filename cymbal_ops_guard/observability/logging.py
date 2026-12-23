"""Structured JSON logging with mandatory PII redaction and trace correlation.

Emits single-line JSON records compatible with Google Cloud Logging
(`severity`, `message`, `logging.googleapis.com/trace`, and structured
`intent` / `outcome` audit fields).
"""

from __future__ import annotations

import json
import logging
import os
import sys
from datetime import datetime, timezone
from typing import Any

from cymbal_ops_guard.observability.pii_redactor import redact_text, redact_value


class StructuredJsonFormatter(logging.Formatter):
    """Formats log records as single-line Cloud Logging compatible JSON."""

    def __init__(self, service_name: str = "cymbal-ops-guard") -> None:
        super().__init__()
        self._service_name = service_name

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(
                record.created, tz=timezone.utc
            ).isoformat(),
            "severity": record.levelname,
            "service": self._service_name,
            "logger": record.name,
            "message": redact_text(record.getMessage()),
        }

        structured_extra = getattr(record, "structured_fields", None)
        if isinstance(structured_extra, dict):
            payload.update(redact_value(structured_extra))

        trace_id = payload.get("trace_id")
        project_id = os.getenv("GOOGLE_CLOUD_PROJECT", "")
        if trace_id and project_id:
            payload["logging.googleapis.com/trace"] = (
                f"projects/{project_id}/traces/{trace_id}"
            )

        if record.exc_info:
            payload["exception"] = redact_text(self.formatException(record.exc_info))

        return json.dumps(payload, default=str, ensure_ascii=True)


def get_structured_logger(
    name: str = "cymbal_ops_guard",
    *,
    stream: Any | None = None,
) -> logging.Logger:
    """Returns a configured JSON logger that always redacts PII and secrets."""
    logger = logging.getLogger(name)
    level_name = os.getenv("CYMBAL_LOG_LEVEL", "INFO").upper()
    logger.setLevel(getattr(logging, level_name, logging.INFO))

    if not logger.handlers:
        handler = logging.StreamHandler(stream or sys.stdout)
        handler.setFormatter(
            StructuredJsonFormatter(
                service_name=os.getenv("CYMBAL_SERVICE_NAME", "cymbal-ops-guard")
            )
        )
        logger.addHandler(handler)
        logger.propagate = False

    return logger


def log_audit_event(
    logger: logging.Logger,
    *,
    event_type: str,
    phase: str,
    agent_name: str,
    action_name: str,
    session_id: str = "",
    trace_id: str = "",
    span_id: str = "",
    intent: dict[str, Any] | None = None,
    outcome: dict[str, Any] | None = None,
    latency_ms: float | None = None,
    level: int = logging.INFO,
) -> dict[str, Any]:
    """Emits a redacted intent-or-outcome structured JSON audit log entry.

    Args:
        logger: Target structured logger.
        event_type: Logical event category (e.g. ``tool_audit``, ``agent_audit``).
        phase: Lifecycle phase (``intent`` before execution, ``outcome`` after).
        agent_name: ADK agent identifier.
        action_name: Tool or agent action identifier.
        session_id: Active ADK session identifier.
        trace_id: Active OpenTelemetry trace ID (hex).
        span_id: Active OpenTelemetry span ID (hex).
        intent: Planned action parameters and rationale (logged before action).
        outcome: Result status, error code, and metrics (logged after action).
        latency_ms: Execution duration in milliseconds for outcome records.
        level: Python logging level.

    Returns:
        The sanitized audit dictionary emitted to the log sink.
    """
    fields: dict[str, Any] = {
        "event_type": event_type,
        "phase": phase,
        "agent_name": agent_name,
        "action_name": action_name,
        "session_id": session_id,
        "trace_id": trace_id,
        "span_id": span_id,
    }
    if intent is not None:
        fields["intent"] = redact_value(intent)
    if outcome is not None:
        fields["outcome"] = redact_value(outcome)
    if latency_ms is not None:
        fields["latency_ms"] = round(latency_ms, 2)

    sanitized = redact_value(fields)
    logger.log(
        level,
        f"{event_type}:{phase} agent={agent_name} action={action_name}",
        extra={"structured_fields": sanitized},
    )
    return sanitized
