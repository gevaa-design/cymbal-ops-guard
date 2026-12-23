"""State-mutating remediation tools with explicit ADK Human-in-the-Loop (HITL) stops.

Every state-mutating action enforces:
1. Strict input validation with guided ``ToolErrorPayload`` recovery hints.
2. Deterministic idempotency keys so retries never duplicate incidents/rollbacks.
3. Explicit ADK ``tool_context.request_confirmation(...)`` HITL pauses before
   SEV-1 incident paging or any production canary rollback.
"""

from __future__ import annotations

import hashlib
from typing import Any

from cymbal_ops_guard.observability.pii_redactor import redact_text
from cymbal_ops_guard.observability.tracing import traced_span
from cymbal_ops_guard.schemas.contracts import (
    IncidentTicketResponse,
    RollbackResponse,
    ToolErrorPayload,
)
from cymbal_ops_guard.tools.data_store import OPS_LEDGER, SYNTHETIC_SERVICES

VALID_SEVERITIES: tuple[str, ...] = ("SEV-1", "SEV-2", "SEV-3")


def _build_idempotency_key(prefix: str, *parts: str) -> str:
    raw = "|".join([prefix, *(p.strip().lower() for p in parts)])
    return f"{prefix}-{hashlib.sha256(raw.encode('utf-8')).hexdigest()[:12]}"


def create_critical_incident(
    service_id: str,
    severity: str,
    summary: str,
    evidence_summary: str,
    tool_context: Any | None = None,
) -> dict[str, Any]:
    """Creates a tracked incident ticket for a Cymbal Retail service degradation.

    For ``SEV-1`` incidents (which page executive on-call responders), this tool
    enforces an explicit Human-in-the-Loop (HITL) confirmation pause via ADK
    ``tool_context.request_confirmation(...)`` before paging. ``SEV-2`` and
    ``SEV-3`` tickets are created idempotently with full audit logging.

    Args:
        service_id: Exact affected Cymbal service ID (e.g., ``checkout-api``).
        severity: Incident severity level: ``SEV-1``, ``SEV-2``, or ``SEV-3``.
        summary: Short one-line incident title (no PII or raw secrets).
        evidence_summary: Concise SLI/log evidence supporting the severity rating.
        tool_context: ADK ``ToolContext`` injected automatically by the runtime.

    Returns:
        A validated ``IncidentTicketResponse`` dict (including ``pending_approval``
        when waiting on human sign-off) or a guided ``ToolErrorPayload``.
    """
    with traced_span(
        "tool.create_critical_incident",
        attributes={"service.id": service_id, "incident.severity": severity},
    ):
        normalized_service = service_id.strip().lower()
        if normalized_service not in SYNTHETIC_SERVICES:
            return ToolErrorPayload(
                error_code="UNKNOWN_SERVICE_ID",
                message=f"Cannot open incident for unknown service '{service_id}'.",
                recovery_hint="Retry with one of the exact services in valid_options.",
                retryable=True,
                valid_options=sorted(SYNTHETIC_SERVICES.keys()),
            ).model_dump()

        normalized_sev = severity.strip().upper()
        if normalized_sev not in VALID_SEVERITIES:
            return ToolErrorPayload(
                error_code="INVALID_SEVERITY",
                message=f"Severity '{severity}' is invalid.",
                recovery_hint="Specify SEV-1, SEV-2, or SEV-3.",
                retryable=True,
                valid_options=list(VALID_SEVERITIES),
            ).model_dump()

        clean_summary = redact_text(summary.strip())
        clean_evidence = redact_text(evidence_summary.strip())
        if len(clean_summary) < 8:
            return ToolErrorPayload(
                error_code="INSUFFICIENT_SUMMARY",
                message="Incident summary is too brief to page on-call responders.",
                recovery_hint="Provide a descriptive summary (>= 8 characters) naming symptom and impact.",
                retryable=True,
            ).model_dump()

        idempotency_key = _build_idempotency_key(
            "inc", normalized_service, normalized_sev, clean_summary
        )
        if idempotency_key in OPS_LEDGER.incidents_by_key:
            existing = OPS_LEDGER.incidents_by_key[idempotency_key]
            return IncidentTicketResponse(
                status="duplicate_prevented",
                ticket_id=existing["ticket_id"],
                idempotency_key=idempotency_key,
                service_id=normalized_service,
                severity=normalized_sev,  # type: ignore[arg-type]
                summary=clean_summary,
                hitl_required=normalized_sev == "SEV-1",
                message=f"Idempotent retry detected; reusing existing ticket {existing['ticket_id']}.",
            ).model_dump()

        # Explicit Human-in-the-Loop (HITL) stop for SEV-1 executive paging.
        if normalized_sev == "SEV-1":
            confirmation = getattr(tool_context, "tool_confirmation", None)
            if confirmation is None:
                if tool_context is not None and hasattr(
                    tool_context, "request_confirmation"
                ):
                    tool_context.request_confirmation(
                        hint=(
                            f"Approve SEV-1 incident paging for '{normalized_service}': "
                            f"{clean_summary}"
                        ),
                        payload={
                            "action": "create_critical_incident",
                            "service_id": normalized_service,
                            "severity": normalized_sev,
                            "summary": clean_summary,
                            "evidence": clean_evidence,
                            "idempotency_key": idempotency_key,
                        },
                    )
                return IncidentTicketResponse(
                    status="pending_approval",
                    ticket_id=None,
                    idempotency_key=idempotency_key,
                    service_id=normalized_service,
                    severity="SEV-1",
                    summary=clean_summary,
                    hitl_required=True,
                    message=(
                        "Paused for Human-in-the-Loop confirmation before opening "
                        "SEV-1 incident and paging executive responders."
                    ),
                ).model_dump()

            if not getattr(confirmation, "confirmed", False):
                return IncidentTicketResponse(
                    status="rejected",
                    ticket_id=None,
                    idempotency_key=idempotency_key,
                    service_id=normalized_service,
                    severity="SEV-1",
                    summary=clean_summary,
                    hitl_required=True,
                    message="Human operator rejected SEV-1 incident escalation; no page sent.",
                ).model_dump()

        ticket_id = OPS_LEDGER.next_incident_id()
        OPS_LEDGER.incidents_by_key[idempotency_key] = {
            "ticket_id": ticket_id,
            "service_id": normalized_service,
            "severity": normalized_sev,
            "summary": clean_summary,
            "evidence": clean_evidence,
        }
        return IncidentTicketResponse(
            status="created",
            ticket_id=ticket_id,
            idempotency_key=idempotency_key,
            service_id=normalized_service,
            severity=normalized_sev,  # type: ignore[arg-type]
            summary=clean_summary,
            hitl_required=normalized_sev == "SEV-1",
            message=f"Created {normalized_sev} incident {ticket_id} for {normalized_service}.",
        ).model_dump()


def execute_canary_rollback(
    service_id: str,
    target_version: str,
    reason: str,
    tool_context: Any | None = None,
) -> dict[str, Any]:
    """Executes a production canary rollback to a verified last-good version.

    ALWAYS pauses for explicit Human-in-the-Loop (HITL) operator confirmation
    via ADK ``tool_context.request_confirmation(...)`` before mutating traffic
    routing. Call this ONLY after ``fetch_service_telemetry`` confirms an active
    SLO breach on a canary release.

    Args:
        service_id: Exact Cymbal service to roll back (e.g., ``checkout-api``).
        target_version: Known-good release tag (must match ``last_good_version``).
        reason: Concise evidence-backed justification for the rollback.
        tool_context: ADK ``ToolContext`` injected automatically by the runtime.

    Returns:
        A validated ``RollbackResponse`` dict (``pending_approval`` prior to
        human sign-off, ``rolled_back`` once approved, ``rejected`` if denied)
        or a guided ``ToolErrorPayload``.
    """
    with traced_span(
        "tool.execute_canary_rollback",
        attributes={"service.id": service_id, "target_version": target_version},
    ):
        normalized_service = service_id.strip().lower()
        if normalized_service not in SYNTHETIC_SERVICES:
            return ToolErrorPayload(
                error_code="UNKNOWN_SERVICE_ID",
                message=f"Service '{service_id}' not found in Cymbal deployment registry.",
                recovery_hint="Retry using an exact service ID from valid_options.",
                retryable=True,
                valid_options=sorted(SYNTHETIC_SERVICES.keys()),
            ).model_dump()

        svc = SYNTHETIC_SERVICES[normalized_service]
        active_version = svc["active_canary_version"]
        last_good = svc["last_good_version"]

        if active_version == last_good:
            return ToolErrorPayload(
                error_code="NO_ACTIVE_CANARY",
                message=(
                    f"Service '{normalized_service}' has no active canary release "
                    f"(already serving {last_good})."
                ),
                recovery_hint="Do not roll back a stable release; recommend observe_only or further RCA.",
                retryable=False,
            ).model_dump()

        if target_version.strip() != last_good:
            return ToolErrorPayload(
                error_code="UNVERIFIED_TARGET_VERSION",
                message=(
                    f"Target version '{target_version}' does not match verified "
                    f"last_good_version '{last_good}'."
                ),
                recovery_hint=(
                    f"Re-call execute_canary_rollback with target_version='{last_good}'."
                ),
                retryable=True,
                valid_options=[last_good],
            ).model_dump()

        clean_reason = redact_text(reason.strip())
        idempotency_key = _build_idempotency_key(
            "rbk", normalized_service, active_version, last_good
        )
        if idempotency_key in OPS_LEDGER.rollbacks_by_key:
            existing = OPS_LEDGER.rollbacks_by_key[idempotency_key]
            return RollbackResponse(
                status="duplicate_prevented",
                rollback_id=existing["rollback_id"],
                idempotency_key=idempotency_key,
                service_id=normalized_service,
                from_version=active_version,
                to_version=last_good,
                hitl_required=True,
                message=f"Rollback {existing['rollback_id']} already completed for this canary.",
            ).model_dump()

        # Mandatory Human-in-the-Loop approval gate before any production mutation.
        confirmation = getattr(tool_context, "tool_confirmation", None)
        if confirmation is None:
            if tool_context is not None and hasattr(
                tool_context, "request_confirmation"
            ):
                tool_context.request_confirmation(
                    hint=(
                        f"Approve production canary rollback for '{normalized_service}' "
                        f"from {active_version} -> {last_good}? Reason: {clean_reason}"
                    ),
                    payload={
                        "action": "execute_canary_rollback",
                        "service_id": normalized_service,
                        "from_version": active_version,
                        "to_version": last_good,
                        "reason": clean_reason,
                        "idempotency_key": idempotency_key,
                    },
                )
            return RollbackResponse(
                status="pending_approval",
                rollback_id=None,
                idempotency_key=idempotency_key,
                service_id=normalized_service,
                from_version=active_version,
                to_version=last_good,
                hitl_required=True,
                message=(
                    f"HITL approval required before rolling back {normalized_service} "
                    f"from {active_version} to {last_good}."
                ),
            ).model_dump()

        if not getattr(confirmation, "confirmed", False):
            return RollbackResponse(
                status="rejected",
                rollback_id=None,
                idempotency_key=idempotency_key,
                service_id=normalized_service,
                from_version=active_version,
                to_version=last_good,
                hitl_required=True,
                message="Operator declined canary rollback; production traffic left unchanged.",
            ).model_dump()

        rollback_id = OPS_LEDGER.next_rollback_id()
        OPS_LEDGER.rollbacks_by_key[idempotency_key] = {
            "rollback_id": rollback_id,
            "service_id": normalized_service,
            "from_version": active_version,
            "to_version": last_good,
            "reason": clean_reason,
        }
        return RollbackResponse(
            status="rolled_back",
            rollback_id=rollback_id,
            idempotency_key=idempotency_key,
            service_id=normalized_service,
            from_version=active_version,
            to_version=last_good,
            hitl_required=True,
            message=(
                f"Rollback {rollback_id} executed after operator approval: "
                f"{normalized_service} shifted from {active_version} to {last_good}."
            ),
        ).model_dump()


def approve_plan_and_exit(
    critique_summary: str,
    rubric_score: int,
    tool_context: Any | None = None,
) -> dict[str, Any]:
    """Terminates the Remediation Critique LoopAgent once the plan passes self-eval.

    Call this tool ONLY when the proposed remediation plan meets all four
    constitution checks: grounded SLI evidence, accurate blast radius, zero
    unapproved production mutations, and clear rollback verification steps.

    Args:
        critique_summary: Brief rationale confirming why the plan passed quality checks.
        rubric_score: Self-evaluation quality score from 1 to 5 (must be >= 4 to exit).
        tool_context: ADK ``ToolContext`` used to trigger ``actions.escalate = True``.

    Returns:
        Structured dict indicating whether the refinement loop exited.
    """
    if rubric_score < 4:
        return ToolErrorPayload(
            error_code="QUALITY_BAR_NOT_MET",
            message=f"Plan scored {rubric_score}/5; minimum passing self-eval score is 4/5.",
            recovery_hint=(
                "Do not exit the loop yet. Return concrete revision feedback so the "
                "remediation planner fixes missing evidence or HITL safety checks."
            ),
            retryable=True,
        ).model_dump()

    if tool_context is not None and hasattr(tool_context, "actions"):
        tool_context.actions.escalate = True

    return {
        "status": "approved",
        "rubric_score": rubric_score,
        "critique_summary": redact_text(critique_summary),
        "loop_exited": True,
    }
