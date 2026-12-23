"""OpenTelemetry distributed tracing setup for Cymbal Ops Guard.

Exports spans to Google Cloud Trace in GCP Standard Mode and falls back to an
in-memory or console span exporter for local development and hermetic tests.
All span attributes are scrubbed through the PII redactor before recording.
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from typing import Any, Iterator

from cymbal_ops_guard.observability.pii_redactor import redact_value

try:
    from opentelemetry import trace
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import (
        BatchSpanProcessor,
        ConsoleSpanExporter,
        SimpleSpanProcessor,
    )
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
        InMemorySpanExporter,
    )

    _OTEL_AVAILABLE = True
except ImportError:  # pragma: no cover - fallback for bare stdlib environments
    trace = None  # type: ignore[assignment]
    _OTEL_AVAILABLE = False


class _FallbackSpan:
    """Minimal no-op span used only when opentelemetry-sdk is unavailable."""

    def __init__(self, name: str, attributes: dict[str, Any] | None = None) -> None:
        self.name = name
        self.attributes: dict[str, Any] = redact_value(attributes or {})
        self.trace_id = "0" * 32
        self.span_id = "0" * 16

    def set_attribute(self, key: str, value: Any) -> None:
        self.attributes[key] = redact_value(value, key_name=key)

    def record_exception(self, exc: BaseException) -> None:
        self.attributes["exception.type"] = type(exc).__name__
        self.attributes["exception.message"] = redact_value(str(exc))


_IN_MEMORY_EXPORTER: Any | None = None
_TRACING_CONFIGURED = False


def configure_tracing(
    *,
    service_name: str | None = None,
    use_cloud_trace: bool | None = None,
    in_memory: bool = False,
) -> Any:
    """Initializes OpenTelemetry tracing once for the application process.

    Args:
        service_name: Logical service name attached to OTel Resource attributes.
        use_cloud_trace: Force-enable/disable Google Cloud Trace export.
            Defaults to the ``CYMBAL_ENABLE_CLOUD_TRACE`` environment variable.
        in_memory: Attach an ``InMemorySpanExporter`` for deterministic tests.

    Returns:
        The configured OpenTelemetry tracer (or ``None`` if OTel is missing).
    """
    global _IN_MEMORY_EXPORTER, _TRACING_CONFIGURED

    if not _OTEL_AVAILABLE:
        return None

    resolved_service = service_name or os.getenv("CYMBAL_SERVICE_NAME", "cymbal-ops-guard")
    if use_cloud_trace is None:
        use_cloud_trace = os.getenv("CYMBAL_ENABLE_CLOUD_TRACE", "False").lower() == "true"

    if not _TRACING_CONFIGURED or in_memory:
        existing = trace.get_tracer_provider()
        if isinstance(existing, TracerProvider):
            provider = existing
        else:
            resource = Resource.create({"service.name": resolved_service})
            provider = TracerProvider(resource=resource)
            trace.set_tracer_provider(provider)

        if in_memory:
            if _IN_MEMORY_EXPORTER is None:
                _IN_MEMORY_EXPORTER = InMemorySpanExporter()
                provider.add_span_processor(SimpleSpanProcessor(_IN_MEMORY_EXPORTER))
        elif use_cloud_trace:
            try:
                from opentelemetry.exporter.cloud_trace import CloudTraceSpanExporter

                project_id = os.getenv("GOOGLE_CLOUD_PROJECT") or None
                exporter = CloudTraceSpanExporter(project_id=project_id)
                provider.add_span_processor(BatchSpanProcessor(exporter))
            except Exception:
                provider.add_span_processor(SimpleSpanProcessor(ConsoleSpanExporter()))
        elif _IN_MEMORY_EXPORTER is None:
            _IN_MEMORY_EXPORTER = InMemorySpanExporter()
            provider.add_span_processor(SimpleSpanProcessor(_IN_MEMORY_EXPORTER))

        _TRACING_CONFIGURED = True

    return trace.get_tracer(resolved_service)


def get_in_memory_exporter() -> Any | None:
    """Returns the active InMemorySpanExporter when running locally or in tests."""
    return _IN_MEMORY_EXPORTER


def get_current_trace_context() -> tuple[str, str]:
    """Returns active ``(trace_id_hex, span_id_hex)`` for log correlation."""
    if not _OTEL_AVAILABLE:
        return ("", "")
    span = trace.get_current_span()
    if span is None:
        return ("", "")
    ctx = span.get_span_context()
    if not ctx or not ctx.is_valid:
        return ("", "")
    return (f"{ctx.trace_id:032x}", f"{ctx.span_id:016x}")


def _flatten_span_attributes(attributes: dict[str, Any]) -> dict[str, Any]:
    """Sanitizes and normalizes attribute values to OTel primitive types."""
    sanitized = redact_value(attributes)
    flattened: dict[str, Any] = {}
    for key, val in sanitized.items():
        if isinstance(val, (str, bool, int, float)):
            flattened[key] = val
        elif val is not None:
            flattened[key] = str(val)
    return flattened


@contextmanager
def traced_span(
    name: str,
    *,
    attributes: dict[str, Any] | None = None,
) -> Iterator[Any]:
    """Context manager creating a PII-redacted OpenTelemetry span.

    Args:
        name: Span name (e.g., ``tool.fetch_service_telemetry``).
        attributes: Structured span attributes (automatically redacted).

    Yields:
        The active OpenTelemetry span (or fallback span).
    """
    safe_attrs = _flatten_span_attributes(attributes or {})
    if not _OTEL_AVAILABLE:
        yield _FallbackSpan(name=name, attributes=safe_attrs)
        return

    tracer = trace.get_tracer(os.getenv("CYMBAL_SERVICE_NAME", "cymbal-ops-guard"))
    with tracer.start_as_current_span(name, attributes=safe_attrs) as span:
        try:
            yield span
        except Exception as exc:
            span.record_exception(exc)
            raise
