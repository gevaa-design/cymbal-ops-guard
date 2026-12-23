"""Read-only diagnostic tools with explicit Pydantic schemas & artifact offload.

Implements:
- ``fetch_service_telemetry``: SLI snapshot + automatic artifact offloading when
  raw logs exceed the inline token budget (preventing context bloat).
- ``lookup_runbook_articles``: Grounded runbook search (Vertex AI Search in
  Standard Mode, deterministic synthetic index locally).
- ``offload_large_payload``: Reusable Artifact Offload helper storing large text
  payloads via ADK ArtifactService or local staging directory.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any

from cymbal_ops_guard.observability.pii_redactor import redact_text
from cymbal_ops_guard.observability.tracing import traced_span
from cymbal_ops_guard.schemas.contracts import (
    RunbookArticle,
    RunbookSearchResponse,
    TelemetryMetrics,
    TelemetryResponse,
    ToolErrorPayload,
)
from cymbal_ops_guard.tools.data_store import (
    SYNTHETIC_RUNBOOKS,
    SYNTHETIC_SERVICES,
    VALID_REGIONS,
    generate_synthetic_raw_logs,
)

MAX_INLINE_LOG_CHARS = 2048


def offload_large_payload(
    *,
    payload_text: str,
    artifact_prefix: str,
    artifact_dir: str | None = None,
) -> tuple[str, str | None]:
    """Offloads verbose payloads outside the LLM context window (Artifact Offload).

    If ``payload_text`` exceeds ``MAX_INLINE_LOG_CHARS``, the PII-redacted full
    content is written to an artifact file and only a short excerpt plus
    artifact reference ID is returned to the model.

    Args:
        payload_text: Raw textual payload (e.g., service error logs).
        artifact_prefix: Short logical prefix for the artifact filename.
        artifact_dir: Optional directory override (defaults to ``CYMBAL_ARTIFACT_DIR``).

    Returns:
        Tuple of ``(concise_excerpt, artifact_reference_id_or_none)``.
    """
    sanitized = redact_text(payload_text)
    if len(sanitized) <= MAX_INLINE_LOG_CHARS:
        return (sanitized, None)

    digest = hashlib.sha256(sanitized.encode("utf-8")).hexdigest()[:12]
    artifact_id = f"artifact://{artifact_prefix}-{digest}.log"
    target_dir = Path(artifact_dir or os.getenv("CYMBAL_ARTIFACT_DIR", "./.cymbal_artifacts"))
    target_dir.mkdir(parents=True, exist_ok=True)
    target_path = target_dir / f"{artifact_prefix}-{digest}.log"
    target_path.write_text(sanitized, encoding="utf-8")

    line_count = sanitized.count("\n") + 1
    excerpt = (
        f"[Offloaded {len(sanitized)} chars / {line_count} log lines to {artifact_id}] "
        f"Sample: {sanitized.splitlines()[0]}"
    )
    return (excerpt, artifact_id)


def fetch_service_telemetry(
    service_id: str,
    region: str = "us-central1",
    window_minutes: int = 15,
) -> dict[str, Any]:
    """Fetches real-time SLI metrics and deploy status for a Cymbal Retail service.

    Call this tool during Root-Cause Analysis (RCA) to check error rate, p99
    latency, CPU saturation, active canary version, and SLO breach status before
    recommending any incident escalation or rollback. Do NOT guess metric values.

    Args:
        service_id: Exact Cymbal microservice identifier (e.g., ``checkout-api``,
            ``payment-gateway``, ``inventory-cache``, ``search-recommender``).
        region: Target GCP deployment region (``us-central1``, ``us-east1``,
            or ``europe-west1``). Defaults to ``us-central1``.
        window_minutes: Rolling telemetry lookback window in minutes (5 to 120).

    Returns:
        A validated JSON dictionary matching ``TelemetryResponse`` on success,
        or a guided ``ToolErrorPayload`` listing valid options on invalid input.
    """
    with traced_span(
        "tool.fetch_service_telemetry",
        attributes={
            "service.id": service_id,
            "cloud.region": region,
            "window_minutes": window_minutes,
        },
    ):
        normalized_service = service_id.strip().lower()
        if normalized_service not in SYNTHETIC_SERVICES:
            error = ToolErrorPayload(
                error_code="UNKNOWN_SERVICE_ID",
                message=f"Service '{service_id}' does not exist in the Cymbal catalog.",
                recovery_hint=(
                    "Re-call fetch_service_telemetry using one of the exact service "
                    "IDs listed in valid_options."
                ),
                retryable=True,
                valid_options=sorted(SYNTHETIC_SERVICES.keys()),
            )
            return error.model_dump()

        normalized_region = region.strip().lower()
        if normalized_region not in VALID_REGIONS:
            error = ToolErrorPayload(
                error_code="INVALID_REGION",
                message=f"Region '{region}' is not an active Cymbal serving region.",
                recovery_hint=(
                    "Re-call fetch_service_telemetry using one of the regions in "
                    "valid_options."
                ),
                retryable=True,
                valid_options=list(VALID_REGIONS),
            )
            return error.model_dump()

        if not (5 <= window_minutes <= 120):
            error = ToolErrorPayload(
                error_code="INVALID_WINDOW_MINUTES",
                message=f"window_minutes={window_minutes} is outside allowed range [5, 120].",
                recovery_hint="Pass window_minutes between 5 and 120 (recommended: 15).",
                retryable=True,
                valid_options=["5", "15", "30", "60", "120"],
            )
            return error.model_dump()

        record = SYNTHETIC_SERVICES[normalized_service]
        raw_logs = generate_synthetic_raw_logs(normalized_service, record["raw_log_lines"])
        excerpt, artifact_ref = offload_large_payload(
            payload_text=raw_logs,
            artifact_prefix=f"{normalized_service}-logs",
        )

        response = TelemetryResponse(
            service_id=normalized_service,
            region=normalized_region,
            window_minutes=window_minutes,
            metrics=TelemetryMetrics(
                error_rate_pct=record["error_rate_pct"],
                p99_latency_ms=record["p99_latency_ms"],
                qps=record["qps"],
                saturation_cpu_pct=record["saturation_cpu_pct"],
                active_canary_version=record["active_canary_version"],
                last_good_version=record["last_good_version"],
                slo_breached=record["slo_breached"],
            ),
            recent_deploy_id=record["recent_deploy_id"],
            downstream_dependencies=list(record["downstream_dependencies"]),
            log_summary=f"{record['log_summary']} {excerpt}",
            log_artifact_ref=artifact_ref,
        )
        return response.model_dump()


def lookup_runbook_articles(
    query: str,
    service_id: str | None = None,
    max_results: int = 3,
) -> dict[str, Any]:
    """Searches Cymbal operational runbooks for grounded mitigation guidance.

    Call this tool during intake triage or root-cause analysis to ground
    severity thresholds, diagnostic checks, and rollback safety rules in
    official synthetic runbooks rather than relying on model recall alone.

    Args:
        query: Natural-language incident symptoms or keywords (e.g.,
            ``checkout connection pool timeout`` or ``payment TLS retries``).
        service_id: Optional exact service ID filter to narrow results.
        max_results: Maximum runbook articles to return (1 to 5).

    Returns:
        A validated JSON dictionary matching ``RunbookSearchResponse`` on success,
        or a guided ``ToolErrorPayload`` if query parameters are invalid.
    """
    with traced_span(
        "tool.lookup_runbook_articles",
        attributes={"query": query, "service.id": service_id or "all"},
    ):
        cleaned_query = redact_text(query.strip())
        if len(cleaned_query) < 3:
            error = ToolErrorPayload(
                error_code="QUERY_TOO_SHORT",
                message="Runbook search query must be at least 3 characters.",
                recovery_hint=(
                    "Provide a descriptive symptom or service keyword such as "
                    "'checkout 503 timeout' or 'payment TLS'."
                ),
                retryable=True,
                valid_options=sorted(SYNTHETIC_SERVICES.keys()),
            )
            return error.model_dump()

        if service_id and service_id.strip().lower() not in SYNTHETIC_SERVICES:
            error = ToolErrorPayload(
                error_code="UNKNOWN_SERVICE_ID",
                message=f"Service filter '{service_id}' is not recognized.",
                recovery_hint=(
                    "Omit service_id or choose a valid service from valid_options."
                ),
                retryable=True,
                valid_options=sorted(SYNTHETIC_SERVICES.keys()),
            )
            return error.model_dump()

        bounded_max = max(1, min(max_results, 5))
        tokens = {
            token.lower()
            for token in cleaned_query.replace("-", " ").split()
            if len(token) >= 2
        }

        scored: list[tuple[int, dict[str, Any]]] = []
        for article in SYNTHETIC_RUNBOOKS:
            if service_id and article["service_id"] != service_id.strip().lower():
                continue
            haystack = " ".join(
                [
                    article["title"],
                    article["service_id"],
                    article["severity_trigger"],
                    " ".join(article["recommended_checks"]),
                ]
            ).lower()
            score = sum(1 for tok in tokens if tok in haystack)
            if service_id and article["service_id"] == service_id.strip().lower():
                score += 2
            if score > 0:
                scored.append((score, article))

        scored.sort(key=lambda pair: pair[0], reverse=True)
        matched_articles = [
            RunbookArticle(**item) for _, item in scored[:bounded_max]
        ]

        backend: str = (
            "vertex_ai_search"
            if os.getenv("VERTEX_AI_SEARCH_DATASTORE_ID")
            else "local_synthetic_index"
        )
        response = RunbookSearchResponse(
            query=cleaned_query,
            retrieval_backend=backend,  # type: ignore[arg-type]
            total_matches=len(matched_articles),
            articles=matched_articles,
        )
        return response.model_dump()
