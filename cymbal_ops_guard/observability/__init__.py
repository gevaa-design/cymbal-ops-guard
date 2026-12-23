"""Observability package: PII redaction, JSON logging, OTel tracing, ADK plugin."""

from cymbal_ops_guard.observability.logging import get_structured_logger, log_audit_event
from cymbal_ops_guard.observability.pii_redactor import (
    contains_pii_or_secret,
    redact_text,
    redact_value,
)
from cymbal_ops_guard.observability.telemetry_plugin import OpsTelemetryPlugin
from cymbal_ops_guard.observability.tracing import (
    configure_tracing,
    get_current_trace_context,
    get_in_memory_exporter,
    traced_span,
)

__all__ = [
    "OpsTelemetryPlugin",
    "configure_tracing",
    "contains_pii_or_secret",
    "get_current_trace_context",
    "get_in_memory_exporter",
    "get_structured_logger",
    "log_audit_event",
    "redact_text",
    "redact_value",
    "traced_span",
]
