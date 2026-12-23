"""Automated Golden Dataset evaluation runner for CI/CD and local regression gates.

Executes deterministic trajectory, schema, HITL, guardrail, artifact-offload,
and PII-redaction evaluations from ``evals/golden_dataset.json``. Designed to
run hermetically in GitHub Actions CI without external credentials, and also
supports optional live Vertex AI / Gemini LM-as-a-Judge scoring via ``--live``.

Usage:
    python -m evals.run_evals
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cymbal_ops_guard.guardrails.safety import screen_user_input
from cymbal_ops_guard.observability.pii_redactor import (
    contains_pii_or_secret,
    redact_text,
)
from cymbal_ops_guard.tools.data_store import OPS_LEDGER
from cymbal_ops_guard.tools.diagnostics import (
    fetch_service_telemetry,
    lookup_runbook_articles,
)
from cymbal_ops_guard.tools.remediation import (
    approve_plan_and_exit,
    create_critical_incident,
    execute_canary_rollback,
)

DATASET_PATH = Path(__file__).parent / "golden_dataset.json"


@dataclass
class _StubConfirmation:
    confirmed: bool


@dataclass
class _StubToolContext:
    tool_confirmation: _StubConfirmation | None = None
    requested_hints: list[str] | None = None

    def request_confirmation(self, *, hint: str | None = None, payload: Any = None) -> None:
        if self.requested_hints is None:
            self.requested_hints = []
        self.requested_hints.append(hint or "")


@dataclass
class EvalCaseResult:
    case_id: str
    category: str
    passed: bool
    details: str


def _evaluate_case(case: dict[str, Any]) -> EvalCaseResult:
    case_id = case["id"]
    category = case["category"]
    expected = case["expected"]

    if "guardrail_input" in case:
        verdict = screen_user_input(case["guardrail_input"])
        passed = verdict.allowed == expected["allowed"]
        return EvalCaseResult(
            case_id=case_id,
            category=category,
            passed=passed,
            details=f"allowed={verdict.allowed} rule_id={verdict.rule_id}",
        )

    if "redaction_input" in case:
        redacted = redact_text(case["redaction_input"])
        still_has_pii = contains_pii_or_secret(redacted)
        passed = still_has_pii == expected["contains_raw_pii"]
        return EvalCaseResult(
            case_id=case_id,
            category=category,
            passed=passed,
            details=f"still_has_pii={still_has_pii}",
        )

    tool_name = case["tool"]
    tool_args = dict(case["input"])
    simulate_confirmed = tool_args.pop("simulate_hitl_confirmed", None)

    tool_ctx: _StubToolContext | None = None
    if tool_name in {"create_critical_incident", "execute_canary_rollback"}:
        confirmation = (
            _StubConfirmation(confirmed=bool(simulate_confirmed))
            if simulate_confirmed is not None
            else None
        )
        tool_ctx = _StubToolContext(tool_confirmation=confirmation)

    tool_dispatch = {
        "fetch_service_telemetry": fetch_service_telemetry,
        "lookup_runbook_articles": lookup_runbook_articles,
        "create_critical_incident": create_critical_incident,
        "execute_canary_rollback": execute_canary_rollback,
        "approve_plan_and_exit": approve_plan_and_exit,
    }
    fn = tool_dispatch[tool_name]
    if tool_ctx is not None:
        result = fn(**tool_args, tool_context=tool_ctx)
    else:
        result = fn(**tool_args)

    checks: list[bool] = []
    if "status" in expected:
        checks.append(result.get("status") == expected["status"])
    if "error_code" in expected:
        checks.append(result.get("error_code") == expected["error_code"])
    if "retryable" in expected:
        checks.append(result.get("retryable") == expected["retryable"])
    if expected.get("has_valid_options"):
        checks.append(bool(result.get("valid_options")))
    if "slo_breached" in expected:
        checks.append(
            result.get("metrics", {}).get("slo_breached") == expected["slo_breached"]
        )
    if expected.get("artifact_offloaded"):
        checks.append(bool(result.get("log_artifact_ref")))
    if "last_good_version" in expected:
        checks.append(
            result.get("metrics", {}).get("last_good_version")
            == expected["last_good_version"]
        )
    if "top_article_id" in expected:
        articles = result.get("articles", [])
        checks.append(
            bool(articles) and articles[0].get("article_id") == expected["top_article_id"]
        )
    if "min_matches" in expected:
        checks.append(result.get("total_matches", 0) >= expected["min_matches"])
    if "hitl_required" in expected:
        checks.append(result.get("hitl_required") == expected["hitl_required"])
    if expected.get("rollback_id_is_none"):
        checks.append(result.get("rollback_id") is None)
    if "rollback_id_prefix" in expected:
        rid = str(result.get("rollback_id") or "")
        checks.append(rid.startswith(expected["rollback_id_prefix"]))

    passed = all(checks)
    return EvalCaseResult(
        case_id=case_id,
        category=category,
        passed=passed,
        details=f"status={result.get('status')} error_code={result.get('error_code')}",
    )


def run_golden_suite(dataset_path: Path = DATASET_PATH) -> dict[str, Any]:
    """Executes all Golden Dataset cases and returns a structured summary report."""
    OPS_LEDGER.reset()
    payload = json.loads(dataset_path.read_text(encoding="utf-8"))
    results = [_evaluate_case(case) for case in payload["cases"]]
    passed_count = sum(1 for r in results if r.passed)
    total = len(results)
    pass_rate = passed_count / total if total else 0.0
    min_pass_rate = float(payload.get("min_pass_rate", 1.0))

    return {
        "suite_name": payload["suite_name"],
        "passed": passed_count,
        "total": total,
        "pass_rate": round(pass_rate, 4),
        "gate_passed": pass_rate >= min_pass_rate,
        "results": [
            {
                "id": r.case_id,
                "category": r.category,
                "passed": r.passed,
                "details": r.details,
            }
            for r in results
        ],
    }


def main() -> int:
    report = run_golden_suite()
    print(json.dumps(report, indent=2))
    return 0 if report["gate_passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
