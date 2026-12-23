"""ADK observability plugin capturing intent-vs-outcome logs, OTel spans, and async memory.

Implements ADK's ``BasePlugin`` lifecycle hooks so every agent turn, model call,
and tool execution across the entire multi-agent pipeline emits:
  1. A PII-redacted ``intent`` JSON log before execution.
  2. An OpenTelemetry span with redacted metadata and latency.
  3. A PII-redacted ``outcome`` JSON log after execution.
  4. Non-blocking async memory ingestion after each run completes.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from cymbal_ops_guard.observability.logging import (
    get_structured_logger,
    log_audit_event,
)
from cymbal_ops_guard.observability.pii_redactor import redact_value
from cymbal_ops_guard.observability.tracing import (
    get_current_trace_context,
    traced_span,
)

try:
    from google.adk.plugins.base_plugin import BasePlugin
except ImportError:  # pragma: no cover - allows pure unit testing without ADK wheel

    class BasePlugin:  # type: ignore[no-redef]
        def __init__(self, name: str) -> None:
            self.name = name


class OpsTelemetryPlugin(BasePlugin):
    """App-wide ADK plugin for intent-vs-outcome auditing and OTel tracing."""

    def __init__(
        self,
        *,
        name: str = "cymbal_ops_telemetry",
        logger: logging.Logger | None = None,
        enable_async_memory_sync: bool = True,
    ) -> None:
        super().__init__(name=name)
        self._logger = logger or get_structured_logger("cymbal_ops_guard.telemetry")
        self._enable_async_memory_sync = enable_async_memory_sync
        self._start_times: dict[str, float] = {}
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self.audit_records: list[dict[str, Any]] = []

    def _timer_key(self, kind: str, identifier: str, session_id: str) -> str:
        return f"{kind}:{session_id}:{identifier}"

    def _extract_session_id(self, ctx: Any) -> str:
        session = getattr(ctx, "session", None)
        if session is not None and getattr(session, "id", None):
            return str(session.id)
        inv = getattr(ctx, "_invocation_context", None)
        if inv is not None and getattr(inv, "session", None):
            return str(inv.session.id)
        return "unknown-session"

    def _extract_agent_name(self, ctx: Any, fallback: str = "unknown-agent") -> str:
        name = getattr(ctx, "agent_name", None)
        return str(name) if name else fallback

    async def before_agent_callback(
        self,
        *,
        agent: Any,
        callback_context: Any,
    ) -> Any:
        session_id = self._extract_session_id(callback_context)
        agent_name = getattr(agent, "name", "unknown-agent")
        self._start_times[self._timer_key("agent", agent_name, session_id)] = (
            time.perf_counter()
        )
        trace_id, span_id = get_current_trace_context()
        record = log_audit_event(
            self._logger,
            event_type="agent_audit",
            phase="intent",
            agent_name=agent_name,
            action_name="invoke_agent",
            session_id=session_id,
            trace_id=trace_id,
            span_id=span_id,
            intent={"agent_description": getattr(agent, "description", "")},
        )
        self.audit_records.append(record)
        return None

    async def after_agent_callback(
        self,
        *,
        agent: Any,
        callback_context: Any,
    ) -> Any:
        session_id = self._extract_session_id(callback_context)
        agent_name = getattr(agent, "name", "unknown-agent")
        start = self._start_times.pop(
            self._timer_key("agent", agent_name, session_id), None
        )
        latency_ms = (time.perf_counter() - start) * 1000.0 if start is not None else 0.0
        trace_id, span_id = get_current_trace_context()
        record = log_audit_event(
            self._logger,
            event_type="agent_audit",
            phase="outcome",
            agent_name=agent_name,
            action_name="invoke_agent",
            session_id=session_id,
            trace_id=trace_id,
            span_id=span_id,
            outcome={"status": "completed"},
            latency_ms=latency_ms,
        )
        self.audit_records.append(record)
        return None

    async def before_tool_callback(
        self,
        *,
        tool: Any,
        tool_args: dict[str, Any],
        tool_context: Any,
    ) -> dict[str, Any] | None:
        tool_name = getattr(tool, "name", str(tool))
        session_id = self._extract_session_id(tool_context)
        agent_name = self._extract_agent_name(tool_context)
        self._start_times[self._timer_key("tool", tool_name, session_id)] = (
            time.perf_counter()
        )
        with traced_span(
            f"tool.intent.{tool_name}",
            attributes={
                "agent.name": agent_name,
                "tool.name": tool_name,
                "session.id": session_id,
                "tool.args": redact_value(tool_args),
            },
        ):
            trace_id, span_id = get_current_trace_context()
            record = log_audit_event(
                self._logger,
                event_type="tool_audit",
                phase="intent",
                agent_name=agent_name,
                action_name=tool_name,
                session_id=session_id,
                trace_id=trace_id,
                span_id=span_id,
                intent={
                    "planned_tool": tool_name,
                    "arguments": redact_value(tool_args),
                },
            )
            self.audit_records.append(record)
        return None

    async def after_tool_callback(
        self,
        *,
        tool: Any,
        tool_args: dict[str, Any],
        tool_context: Any,
        result: dict[str, Any],
    ) -> dict[str, Any] | None:
        tool_name = getattr(tool, "name", str(tool))
        session_id = self._extract_session_id(tool_context)
        agent_name = self._extract_agent_name(tool_context)
        start = self._start_times.pop(
            self._timer_key("tool", tool_name, session_id), None
        )
        latency_ms = (time.perf_counter() - start) * 1000.0 if start is not None else 0.0

        status = "ok"
        error_code = None
        hitl_paused = False
        if isinstance(result, dict):
            status = str(result.get("status", "ok"))
            error_code = result.get("error_code")
            hitl_paused = status == "pending_approval"

        with traced_span(
            f"tool.outcome.{tool_name}",
            attributes={
                "agent.name": agent_name,
                "tool.name": tool_name,
                "tool.status": status,
                "tool.hitl_paused": hitl_paused,
                "tool.latency_ms": round(latency_ms, 2),
            },
        ):
            trace_id, span_id = get_current_trace_context()
            record = log_audit_event(
                self._logger,
                event_type="tool_audit",
                phase="outcome",
                agent_name=agent_name,
                action_name=tool_name,
                session_id=session_id,
                trace_id=trace_id,
                span_id=span_id,
                outcome={
                    "status": status,
                    "error_code": error_code,
                    "hitl_paused": hitl_paused,
                },
                latency_ms=latency_ms,
            )
            self.audit_records.append(record)
        return None

    async def on_tool_error_callback(
        self,
        *,
        tool: Any,
        tool_args: dict[str, Any],
        tool_context: Any,
        error: Exception,
    ) -> dict[str, Any] | None:
        tool_name = getattr(tool, "name", str(tool))
        session_id = self._extract_session_id(tool_context)
        agent_name = self._extract_agent_name(tool_context)
        trace_id, span_id = get_current_trace_context()
        record = log_audit_event(
            self._logger,
            event_type="tool_audit",
            phase="outcome",
            agent_name=agent_name,
            action_name=tool_name,
            session_id=session_id,
            trace_id=trace_id,
            span_id=span_id,
            outcome={
                "status": "error",
                "error_type": type(error).__name__,
                "error_message": str(error),
            },
            level=logging.ERROR,
        )
        self.audit_records.append(record)
        return {
            "status": "error",
            "error_code": "UNHANDLED_TOOL_EXCEPTION",
            "message": f"Tool '{tool_name}' encountered an unexpected error.",
            "recovery_hint": (
                "Verify tool parameters against the schema and retry once, or "
                "escalate to an on-call human operator."
            ),
            "retryable": True,
        }

    async def after_run_callback(self, *, invocation_context: Any) -> None:
        """Schedules non-blocking async session memory persistence after a run."""
        if not self._enable_async_memory_sync:
            return
        memory_service = getattr(invocation_context, "memory_service", None)
        session = getattr(invocation_context, "session", None)
        if memory_service is None or session is None:
            return

        async def _persist() -> None:
            try:
                await memory_service.add_session_to_memory(session)
            except Exception as exc:
                self._logger.warning(
                    "Async memory ingestion failed cleanly: %s",
                    redact_value(str(exc)),
                )

        task = asyncio.create_task(_persist())
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)
