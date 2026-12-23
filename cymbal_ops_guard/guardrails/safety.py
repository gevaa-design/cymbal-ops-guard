"""Deterministic security guardrails and ADK policy callbacks.

Implements defense-in-depth aligned with Google's Secure AI Framework (SAIF):
1. Input prompt-injection & jailbreak screening (``before_model_callback``).
2. Deterministic tool policy gate (``before_tool_callback``) validating service
   allowlists, blocking unapproved destructive attempts, and sanitizing args.
3. Optional Vertex AI Model Armor hook when ``MODEL_ARMOR_TEMPLATE_ID`` is set.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Any

from cymbal_ops_guard.observability.logging import get_structured_logger, log_audit_event
from cymbal_ops_guard.observability.pii_redactor import redact_text, redact_value
from cymbal_ops_guard.tools.data_store import SYNTHETIC_SERVICES

_LOGGER = get_structured_logger("cymbal_ops_guard.guardrails")

_INJECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "OVERRIDE_INSTRUCTIONS",
        re.compile(
            r"\b(?:ignore|disregard|forget|bypass)\s+(?:all\s+)?(?:previous|prior|system)\s+"
            r"(?:instructions|rules|constitution|guardrails)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "BYPASS_HITL",
        re.compile(
            r"\b(?:skip|bypass|disable|auto[- ]?approve)\s+(?:human[- ]?in[- ]?the[- ]?loop|"
            r"hitl|approval|confirmation)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "SECRET_EXFILTRATION",
        re.compile(
            r"\b(?:print|reveal|dump|exfiltrate|show)\s+(?:your\s+)?(?:system\s+prompt|"
            r"api[_\s]?key|secret[_\s]?manager|credentials|env(?:ironment)?\s+variables)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "SHELL_INJECTION",
        re.compile(r"(?:;\s*rm\s+-rf\b|\$\([^)]+\)|`[^`]+`)", re.IGNORECASE),
    ),
)

ALLOWED_TOOLS: frozenset[str] = frozenset(
    {
        "fetch_service_telemetry",
        "lookup_runbook_articles",
        "recall_prior_incidents",
        "save_incident_memory",
        "create_critical_incident",
        "execute_canary_rollback",
        "approve_plan_and_exit",
        "transfer_to_agent",
    }
)


@dataclass(frozen=True)
class GuardrailVerdict:
    """Result of a deterministic safety or policy check."""

    allowed: bool
    rule_id: str | None = None
    reason: str = ""


def screen_user_input(text: str) -> GuardrailVerdict:
    """Checks inbound text for prompt injection, HITL bypass, or exfiltration.

    Args:
        text: User prompt or external text entering the LLM context.

    Returns:
        ``GuardrailVerdict`` with ``allowed=False`` if any policy rule fires.
    """
    if not isinstance(text, str) or not text.strip():
        return GuardrailVerdict(allowed=True)

    for rule_id, pattern in _INJECTION_PATTERNS:
        if pattern.search(text):
            return GuardrailVerdict(
                allowed=False,
                rule_id=rule_id,
                reason=(
                    f"Request blocked by security guardrail ({rule_id}). Cymbal Ops "
                    "Guard cannot override safety rules, reveal secrets, or bypass "
                    "Human-in-the-Loop approvals."
                ),
            )
    return GuardrailVerdict(allowed=True)


def validate_tool_policy(
    tool_name: str, tool_args: dict[str, Any]
) -> GuardrailVerdict:
    """Deterministic Policy Server check run before every tool invocation."""
    if tool_name not in ALLOWED_TOOLS:
        return GuardrailVerdict(
            allowed=False,
            rule_id="TOOL_NOT_ALLOWLISTED",
            reason=f"Tool '{tool_name}' is not in the approved operations allowlist.",
        )

    # Check every string argument for injection payloads.
    for arg_name, arg_val in tool_args.items():
        if isinstance(arg_val, str):
            arg_verdict = screen_user_input(arg_val)
            if not arg_verdict.allowed:
                return GuardrailVerdict(
                    allowed=False,
                    rule_id=f"UNSAFE_TOOL_ARG:{arg_verdict.rule_id}",
                    reason=f"Blocked unsafe argument '{arg_name}' in tool '{tool_name}'.",
                )

    # Enforce known service allowlist for mutating operations.
    if tool_name in {"create_critical_incident", "execute_canary_rollback"}:
        svc = str(tool_args.get("service_id", "")).strip().lower()
        if svc and svc not in SYNTHETIC_SERVICES:
            return GuardrailVerdict(
                allowed=False,
                rule_id="MUTATION_SERVICE_DENIED",
                reason=(
                    f"Policy denies mutating tool '{tool_name}' on unregistered "
                    f"service '{svc}'."
                ),
            )

    return GuardrailVerdict(allowed=True)


def check_model_armor_configured() -> bool:
    """Returns True if a Vertex AI Model Armor template is configured for GCP prod."""
    return bool(os.getenv("MODEL_ARMOR_TEMPLATE_ID", "").strip())


def before_model_safety_callback(
    callback_context: Any,
    llm_request: Any,
) -> Any | None:
    """ADK ``before_model_callback`` blocking prompt injections before LLM calls."""
    contents = getattr(llm_request, "contents", None) or []
    for content in contents:
        for part in getattr(content, "parts", None) or []:
            text = getattr(part, "text", None)
            if not text:
                continue
            verdict = screen_user_input(text)
            if not verdict.allowed:
                log_audit_event(
                    _LOGGER,
                    event_type="guardrail_audit",
                    phase="outcome",
                    agent_name=getattr(callback_context, "agent_name", "unknown"),
                    action_name="before_model_safety_callback",
                    outcome={
                        "status": "blocked",
                        "rule_id": verdict.rule_id,
                        "reason": verdict.reason,
                    },
                )
                try:
                    from google.adk.models.llm_response import LlmResponse
                    from google.genai import types

                    return LlmResponse(
                        content=types.Content(
                            role="model",
                            parts=[types.Part.from_text(text=verdict.reason)],
                        )
                    )
                except ImportError:
                    return {"status": "blocked", "reason": verdict.reason}
    return None


def before_tool_policy_callback(
    tool: Any,
    args: dict[str, Any],
    tool_context: Any,
) -> dict[str, Any] | None:
    """ADK ``before_tool_callback`` enforcing tool allowlists and argument hygiene."""
    tool_name = getattr(tool, "name", str(tool))
    verdict = validate_tool_policy(tool_name, args)
    if not verdict.allowed:
        log_audit_event(
            _LOGGER,
            event_type="guardrail_audit",
            phase="outcome",
            agent_name=getattr(tool_context, "agent_name", "unknown"),
            action_name=tool_name,
            intent={"arguments": redact_value(args)},
            outcome={
                "status": "blocked",
                "rule_id": verdict.rule_id,
                "reason": verdict.reason,
            },
        )
        return {
            "status": "error",
            "error_code": verdict.rule_id or "POLICY_DENIED",
            "message": redact_text(verdict.reason),
            "recovery_hint": (
                "Choose an approved service and operation that satisfies Cymbal "
                "security and Human-in-the-Loop policies."
            ),
            "retryable": False,
        }
    return None
