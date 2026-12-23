"""Unit tests for async memory, structured JSON intent/outcome logs, OTel & routing."""

from __future__ import annotations

import asyncio
import io
import json
import logging

from cymbal_ops_guard.config.models import ModelRoutingConfig
from cymbal_ops_guard.config.secrets import SecretAccessError, get_secret
from cymbal_ops_guard.memory.memory_store import AsyncIncidentMemoryStore
from cymbal_ops_guard.observability.logging import (
    StructuredJsonFormatter,
    log_audit_event,
)
from cymbal_ops_guard.observability.telemetry_plugin import OpsTelemetryPlugin
from cymbal_ops_guard.observability.tracing import (
    configure_tracing,
    get_in_memory_exporter,
    traced_span,
)


def test_model_routing_separates_flash_and_pro_tiers() -> None:
    cfg = ModelRoutingConfig()
    assert "flash" in cfg.model_for_role("triage")
    assert "flash" in cfg.model_for_role("coordinator")
    assert "pro" in cfg.model_for_role("rca")
    assert "pro" in cfg.model_for_role("quality_critic")


def test_async_memory_store_redacts_and_searches(tmp_path) -> None:
    async def _run() -> None:
        store = AsyncIncidentMemoryStore(tmp_path / "memories.db")
        task = store.schedule_background_save(
            service_id="checkout-api",
            summary="Pool exhaustion reported by sre@example.com on canary v2.14",
            resolution="Rolled back to v2.13.4 after HITL approval",
            tags=["canary", "connection-pool"],
        )
        saved = await task
        await store.flush_background_tasks()
        assert saved["status"] == "saved"
        assert "sre@example.com" not in saved["summary"]

        matches = await store.search_memories(
            query="checkout canary pool", service_id="checkout-api"
        )
        assert len(matches) == 1
        assert "v2.13.4" in matches[0]["resolution"]
        store.close()

    asyncio.run(_run())


def test_structured_json_logging_and_telemetry_plugin_intent_outcome() -> None:
    buf = io.StringIO()
    logger = logging.getLogger("test.cymbal.json")
    logger.handlers.clear()
    handler = logging.StreamHandler(buf)
    handler.setFormatter(StructuredJsonFormatter("cymbal-ops-guard"))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False

    plugin = OpsTelemetryPlugin(logger=logger, enable_async_memory_sync=False)

    class _Tool:
        name = "fetch_service_telemetry"

    class _Session:
        id = "sess-42"

    class _Ctx:
        agent_name = "rca_specialist"
        session = _Session()

    async def _run() -> None:
        await plugin.before_tool_callback(
            tool=_Tool(),
            tool_args={"service_id": "checkout-api", "reporter": "ops@example.com"},
            tool_context=_Ctx(),
        )
        await plugin.after_tool_callback(
            tool=_Tool(),
            tool_args={"service_id": "checkout-api"},
            tool_context=_Ctx(),
            result={"status": "ok"},
        )

    asyncio.run(_run())

    lines = [json.loads(line) for line in buf.getvalue().strip().splitlines()]
    assert len(lines) == 2
    assert lines[0]["phase"] == "intent"
    assert lines[1]["phase"] == "outcome"
    assert "ops@example.com" not in json.dumps(lines[0])
    assert "[REDACTED_EMAIL]" in json.dumps(lines[0])
    assert lines[1]["outcome"]["status"] == "ok"


def test_otel_tracing_records_redacted_spans() -> None:
    configure_tracing(in_memory=True)
    exporter = get_in_memory_exporter()
    if exporter is not None:
        exporter.clear()

    with traced_span(
        "test.span.pii", attributes={"user.email": "alice@example.com", "svc": "checkout-api"}
    ):
        pass

    if exporter is not None:
        spans = exporter.get_finished_spans()
        assert any(s.name == "test.span.pii" for s in spans)
        target = [s for s in spans if s.name == "test.span.pii"][-1]
        assert target.attributes["user.email"] == "[REDACTED_EMAIL]"


def test_secrets_loader_rejects_placeholder_values(monkeypatch) -> None:
    get_secret.cache_clear()
    monkeypatch.setenv("GOOGLE_GENAI_USE_VERTEXAI", "False")
    monkeypatch.setenv("GOOGLE_API_KEY", "REPLACE_WITH_LOCAL_DEV_KEY")

    raised = False
    try:
        get_secret("cymbal-ops-guard-api-key", env_fallback="GOOGLE_API_KEY", required=True)
    except SecretAccessError:
        raised = True
    assert raised is True


def test_log_audit_event_returns_sanitized_dict() -> None:
    logger = logging.getLogger("test.cymbal.audit")
    logger.handlers.clear()
    logger.addHandler(logging.NullHandler())
    record = log_audit_event(
        logger,
        event_type="tool_audit",
        phase="intent",
        agent_name="triage_agent",
        action_name="lookup_runbook_articles",
        intent={"query": "timeout from 10.0.0.5"},
    )
    assert "[REDACTED_IPV4]" in record["intent"]["query"]
