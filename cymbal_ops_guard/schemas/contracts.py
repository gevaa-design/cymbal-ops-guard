"""Strict Pydantic v2 JSON input/output schemas and guided recovery errors.

Every tool and structured agent handoff in Cymbal Ops Guard validates inputs
and outputs against explicit JSON schemas so downstream agents never parse
free-form text or crash on raw tracebacks.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ToolErrorPayload(BaseModel):
    """Structured error contract that guides the LLM to recover cleanly."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["error"] = "error"
    error_code: str = Field(
        ...,
        description="Machine-readable error code (e.g., UNKNOWN_SERVICE_ID).",
    )
    message: str = Field(
        ...,
        description="Concise human-readable explanation of why the call failed.",
    )
    recovery_hint: str = Field(
        ...,
        description="Actionable next step the agent should take to self-correct.",
    )
    retryable: bool = Field(
        default=False,
        description="Whether retrying after adjusting parameters can succeed.",
    )
    valid_options: list[str] = Field(
        default_factory=list,
        description="Allowed parameter values when input validation fails.",
    )


class TelemetryMetrics(BaseModel):
    """Structured SLI snapshot for a synthetic Cymbal Retail microservice."""

    model_config = ConfigDict(extra="forbid")

    error_rate_pct: float = Field(..., ge=0.0, le=100.0)
    p99_latency_ms: int = Field(..., ge=0)
    qps: int = Field(..., ge=0)
    saturation_cpu_pct: float = Field(..., ge=0.0, le=100.0)
    active_canary_version: str
    last_good_version: str
    slo_breached: bool


class TelemetryResponse(BaseModel):
    """Validated JSON output returned by ``fetch_service_telemetry``."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"] = "ok"
    service_id: str
    region: str
    window_minutes: int
    metrics: TelemetryMetrics
    recent_deploy_id: str
    downstream_dependencies: list[str]
    log_summary: str
    log_artifact_ref: str | None = Field(
        default=None,
        description="Artifact reference ID when raw log payload is offloaded.",
    )


class RunbookArticle(BaseModel):
    """Single grounded runbook match retrieved from the operations corpus."""

    model_config = ConfigDict(extra="forbid")

    article_id: str
    title: str
    service_id: str
    severity_trigger: str
    recommended_checks: list[str]
    rollback_safe: bool
    citation_uri: str


class RunbookSearchResponse(BaseModel):
    """Validated JSON output returned by ``lookup_runbook_articles``."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"] = "ok"
    query: str
    retrieval_backend: Literal["vertex_ai_search", "local_synthetic_index"]
    total_matches: int
    articles: list[RunbookArticle]


class TriageSummary(BaseModel):
    """Structured output contract produced by the Triage Agent (Flash)."""

    model_config = ConfigDict(extra="forbid")

    service_id: str = Field(..., description="Affected synthetic Cymbal service ID.")
    region: str = Field(default="us-central1")
    severity: Literal["SEV-1", "SEV-2", "SEV-3", "SEV-4"]
    symptom_summary: str
    requires_root_cause_analysis: bool = True
    matched_runbook_ids: list[str] = Field(default_factory=list)


class RootCauseReport(BaseModel):
    """Structured output contract produced by the RCA Specialist (Pro)."""

    model_config = ConfigDict(extra="forbid")

    service_id: str
    probable_root_cause: str
    evidence_citations: list[str]
    blast_radius: Literal["single_region", "multi_region", "checkout_critical"]
    recommended_action: Literal[
        "observe_only",
        "create_incident_only",
        "canary_rollback_with_hitl",
    ]
    confidence_score: float = Field(..., ge=0.0, le=1.0)


class IncidentTicketResponse(BaseModel):
    """Validated JSON output returned by ``create_critical_incident``."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["created", "pending_approval", "rejected", "duplicate_prevented"]
    ticket_id: str | None = None
    idempotency_key: str
    service_id: str
    severity: Literal["SEV-1", "SEV-2", "SEV-3"]
    summary: str
    hitl_required: bool = False
    message: str


class RollbackResponse(BaseModel):
    """Validated JSON output returned by ``execute_canary_rollback``."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["rolled_back", "pending_approval", "rejected", "duplicate_prevented"]
    rollback_id: str | None = None
    idempotency_key: str
    service_id: str
    from_version: str
    to_version: str
    hitl_required: bool = True
    message: str
