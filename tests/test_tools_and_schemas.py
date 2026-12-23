"""Unit tests for Tool & Interface Design (schemas, guided recovery, offload, HITL)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from cymbal_ops_guard.tools.data_store import OPS_LEDGER
from cymbal_ops_guard.tools.diagnostics import (
    fetch_service_telemetry,
    lookup_runbook_articles,
    offload_large_payload,
)
from cymbal_ops_guard.tools.remediation import (
    approve_plan_and_exit,
    create_critical_incident,
    execute_canary_rollback,
)


@dataclass
class _MockConfirmation:
    confirmed: bool


@dataclass
class _MockActions:
    escalate: bool = False


@dataclass
class _MockToolContext:
    tool_confirmation: _MockConfirmation | None = None
    actions: _MockActions = field(default_factory=_MockActions)
    requested: list[dict[str, Any]] = field(default_factory=list)

    def request_confirmation(
        self, *, hint: str | None = None, payload: Any = None
    ) -> None:
        self.requested.append({"hint": hint, "payload": payload})


def test_fetch_service_telemetry_valid_and_offloads_logs(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("CYMBAL_ARTIFACT_DIR", str(tmp_path))
    result = fetch_service_telemetry(
        service_id="checkout-api", region="us-central1", window_minutes=15
    )
    assert result["status"] == "ok"
    assert result["metrics"]["slo_breached"] is True
    assert result["metrics"]["last_good_version"] == "v2.13.4"
    assert result["log_artifact_ref"] is not None
    assert result["log_artifact_ref"].startswith("artifact://checkout-api-logs-")


def test_fetch_service_telemetry_guided_recovery_on_unknown_service() -> None:
    result = fetch_service_telemetry(service_id="nonexistent-svc")
    assert result["status"] == "error"
    assert result["error_code"] == "UNKNOWN_SERVICE_ID"
    assert result["retryable"] is True
    assert "checkout-api" in result["valid_options"]
    assert "valid_options" in result["recovery_hint"]


def test_lookup_runbook_articles_returns_grounded_match() -> None:
    result = lookup_runbook_articles(
        query="checkout connection pool", service_id="checkout-api"
    )
    assert result["status"] == "ok"
    assert result["total_matches"] >= 1
    assert result["articles"][0]["article_id"] == "RB-101"


def test_offload_large_payload_redacts_pii_before_writing(tmp_path) -> None:
    big_log = ("error user=alice@example.com ip=10.1.2.3\n") * 120
    excerpt, ref = offload_large_payload(
        payload_text=big_log,
        artifact_prefix="test-logs",
        artifact_dir=str(tmp_path),
    )
    assert ref is not None
    assert "alice@example.com" not in excerpt
    written = list(tmp_path.glob("test-logs-*.log"))
    assert len(written) == 1
    assert "alice@example.com" not in written[0].read_text(encoding="utf-8")


def test_canary_rollback_enforces_hitl_pause_approve_and_reject() -> None:
    OPS_LEDGER.reset()

    # 1. Initial call with no confirmation must pause and call request_confirmation.
    pause_ctx = _MockToolContext(tool_confirmation=None)
    paused = execute_canary_rollback(
        service_id="checkout-api",
        target_version="v2.13.4",
        reason="Canary error spike 6.8%",
        tool_context=pause_ctx,
    )
    assert paused["status"] == "pending_approval"
    assert paused["rollback_id"] is None
    assert len(pause_ctx.requested) == 1

    # 2. Rejected call must abort cleanly without mutating state.
    reject_ctx = _MockToolContext(tool_confirmation=_MockConfirmation(confirmed=False))
    rejected = execute_canary_rollback(
        service_id="checkout-api",
        target_version="v2.13.4",
        reason="Canary error spike 6.8%",
        tool_context=reject_ctx,
    )
    assert rejected["status"] == "rejected"
    assert rejected["rollback_id"] is None

    # 3. Approved call executes and subsequent identical call is idempotent.
    approve_ctx = _MockToolContext(tool_confirmation=_MockConfirmation(confirmed=True))
    done = execute_canary_rollback(
        service_id="checkout-api",
        target_version="v2.13.4",
        reason="Canary error spike 6.8%",
        tool_context=approve_ctx,
    )
    assert done["status"] == "rolled_back"
    assert done["rollback_id"].startswith("RBK-")

    dup = execute_canary_rollback(
        service_id="checkout-api",
        target_version="v2.13.4",
        reason="Canary error spike 6.8%",
        tool_context=approve_ctx,
    )
    assert dup["status"] == "duplicate_prevented"
    assert dup["rollback_id"] == done["rollback_id"]


def test_create_critical_incident_sev1_hitl_and_sev2_direct() -> None:
    OPS_LEDGER.reset()

    sev1_ctx = _MockToolContext(tool_confirmation=None)
    sev1 = create_critical_incident(
        service_id="checkout-api",
        severity="SEV-1",
        summary="Checkout API 503 outage in us-central1",
        evidence_summary="error_rate_pct=6.8 p99=1480ms",
        tool_context=sev1_ctx,
    )
    assert sev1["status"] == "pending_approval"
    assert len(sev1_ctx.requested) == 1

    sev2 = create_critical_incident(
        service_id="payment-gateway",
        severity="SEV-2",
        summary="Payment gateway elevated TLS handshake retries",
        evidence_summary="error_rate_pct=2.9 p99=920ms",
    )
    assert sev2["status"] == "created"
    assert sev2["ticket_id"].startswith("INC-")


def test_approve_plan_and_exit_enforces_minimum_score() -> None:
    ctx = _MockToolContext()
    fail = approve_plan_and_exit("Needs work", rubric_score=3, tool_context=ctx)
    assert fail["status"] == "error"
    assert ctx.actions.escalate is False

    ok = approve_plan_and_exit("Grounded and safe", rubric_score=5, tool_context=ctx)
    assert ok["status"] == "approved"
    assert ctx.actions.escalate is True
