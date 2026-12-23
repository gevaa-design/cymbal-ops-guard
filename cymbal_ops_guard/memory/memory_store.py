"""Async long-term memory management for cross-session operational learning.

Supports:
- ``VertexAiMemoryBankService`` in GCP Standard Mode (Agent Engine Memory Bank).
- ``AsyncIncidentMemoryStore`` backed by async SQLite/in-memory storage locally,
  with mandatory PII redaction before writing any memory entry.
- Non-blocking background persistence via ``asyncio.create_task`` plus async
  agent tools (``save_incident_memory``, ``recall_prior_incidents``).
"""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cymbal_ops_guard.observability.pii_redactor import redact_text, redact_value
from cymbal_ops_guard.observability.tracing import traced_span


class AsyncIncidentMemoryStore:
    """Async SQLite-backed long-term memory store for historical incidents."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self._db_path = str(db_path)
        self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
        self._lock = asyncio.Lock()
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self._init_schema()

    def _init_schema(self) -> None:
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS incident_memories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                service_id TEXT NOT NULL,
                summary TEXT NOT NULL,
                resolution TEXT NOT NULL,
                tags_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        self._conn.commit()

    async def save_memory(
        self,
        *,
        service_id: str,
        summary: str,
        resolution: str,
        tags: list[str] | None = None,
    ) -> dict[str, Any]:
        """Asynchronously redacts and persists a resolved incident memory."""
        clean_service = redact_text(service_id.strip().lower())
        clean_summary = redact_text(summary.strip())
        clean_resolution = redact_text(resolution.strip())
        clean_tags = [redact_text(t.strip().lower()) for t in (tags or []) if t.strip()]
        now = datetime.now(timezone.utc).isoformat()

        async with self._lock:
            def _write() -> int:
                cur = self._conn.execute(
                    """
                    INSERT INTO incident_memories
                        (service_id, summary, resolution, tags_json, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        clean_service,
                        clean_summary,
                        clean_resolution,
                        json.dumps(clean_tags),
                        now,
                    ),
                )
                self._conn.commit()
                return int(cur.lastrowid or 0)

            row_id = await asyncio.to_thread(_write)

        return {
            "status": "saved",
            "memory_id": row_id,
            "service_id": clean_service,
            "summary": clean_summary,
            "resolution": clean_resolution,
            "tags": clean_tags,
            "created_at": now,
        }

    def schedule_background_save(
        self,
        *,
        service_id: str,
        summary: str,
        resolution: str,
        tags: list[str] | None = None,
    ) -> asyncio.Task[dict[str, Any]]:
        """Schedules non-blocking memory persistence without stalling the response."""
        task = asyncio.create_task(
            self.save_memory(
                service_id=service_id,
                summary=summary,
                resolution=resolution,
                tags=tags,
            )
        )
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)
        return task

    async def search_memories(
        self,
        *,
        query: str,
        service_id: str | None = None,
        limit: int = 5,
    ) -> list[dict[str, Any]]:
        """Asynchronously retrieves relevant past incident lessons."""
        tokens = {
            t.lower()
            for t in redact_text(query).replace("-", " ").split()
            if len(t) >= 2
        }
        bounded_limit = max(1, min(limit, 10))

        async with self._lock:
            def _read() -> list[tuple[Any, ...]]:
                if service_id:
                    cur = self._conn.execute(
                        """
                        SELECT id, service_id, summary, resolution, tags_json, created_at
                        FROM incident_memories
                        WHERE service_id = ?
                        ORDER BY id DESC
                        """,
                        (service_id.strip().lower(),),
                    )
                else:
                    cur = self._conn.execute(
                        """
                        SELECT id, service_id, summary, resolution, tags_json, created_at
                        FROM incident_memories
                        ORDER BY id DESC
                        """
                    )
                return cur.fetchall()

            rows = await asyncio.to_thread(_read)

        scored: list[tuple[int, dict[str, Any]]] = []
        for row in rows:
            row_id, svc, summary, resolution, tags_json, created_at = row
            tags = json.loads(tags_json)
            haystack = f"{svc} {summary} {resolution} {' '.join(tags)}".lower()
            score = sum(1 for tok in tokens if tok in haystack)
            if service_id and svc == service_id.strip().lower():
                score += 1
            if score > 0 or not tokens:
                scored.append(
                    (
                        score,
                        {
                            "memory_id": row_id,
                            "service_id": svc,
                            "summary": summary,
                            "resolution": resolution,
                            "tags": tags,
                            "created_at": created_at,
                        },
                    )
                )

        scored.sort(key=lambda item: item[0], reverse=True)
        return [record for _, record in scored[:bounded_limit]]

    async def flush_background_tasks(self) -> None:
        """Awaits all pending async background memory saves (useful in tests/shutdown)."""
        if self._background_tasks:
            await asyncio.gather(*list(self._background_tasks), return_exceptions=True)

    def close(self) -> None:
        self._conn.close()


DEFAULT_MEMORY_STORE = AsyncIncidentMemoryStore(":memory:")


def create_adk_memory_service(
    *,
    project: str | None = None,
    location: str | None = None,
    agent_engine_id: str | None = None,
) -> Any:
    """Returns ADK ``VertexAiMemoryBankService`` in Standard Mode or ``InMemoryMemoryService``."""
    backend = os.getenv("CYMBAL_MEMORY_BACKEND", "local").strip().lower()
    resolved_engine_id = agent_engine_id or os.getenv("AGENT_ENGINE_ID", "").strip()

    if backend == "vertex_ai" and resolved_engine_id:
        from google.adk.memory import VertexAiMemoryBankService

        return VertexAiMemoryBankService(
            project=project or os.getenv("GOOGLE_CLOUD_PROJECT"),
            location=location or os.getenv("GOOGLE_CLOUD_LOCATION", "us-central1"),
            agent_engine_id=resolved_engine_id,
        )

    from google.adk.memory import InMemoryMemoryService

    return InMemoryMemoryService()


async def save_incident_memory(
    service_id: str,
    summary: str,
    resolution: str,
    tags: list[str] | None = None,
    tool_context: Any | None = None,
) -> dict[str, Any]:
    """Asynchronously persists a post-incident lesson into long-term memory.

    Call this tool after an incident is diagnosed or resolved so future sessions
    can recall recurring root causes and verified mitigations without re-running
    expensive investigations. All inputs are PII-redacted before storage.

    Args:
        service_id: Exact Cymbal service ID (e.g., ``checkout-api``).
        summary: Concise summary of the incident symptom and root cause.
        resolution: Verified mitigation or rollback outcome.
        tags: Optional list of short taxonomy tags (e.g., ``["canary", "pool"]``).
        tool_context: Optional ADK ``ToolContext`` (also mirrors key into session state).

    Returns:
        Structured JSON confirmation with ``memory_id`` and redacted fields.
    """
    with traced_span("memory.save_incident_memory", attributes={"service.id": service_id}):
        saved = await DEFAULT_MEMORY_STORE.save_memory(
            service_id=service_id,
            summary=summary,
            resolution=resolution,
            tags=tags,
        )
        if tool_context is not None and hasattr(tool_context, "state"):
            tool_context.state["last_saved_memory_id"] = saved["memory_id"]
        return redact_value(saved)


async def recall_prior_incidents(
    query: str,
    service_id: str | None = None,
    limit: int = 3,
) -> dict[str, Any]:
    """Asynchronously searches long-term memory for similar historical incidents.

    Call this tool during intake triage to check whether a service previously
    experienced a similar canary regression or latency spike.

    Args:
        query: Keywords describing current symptoms or service behavior.
        service_id: Optional exact Cymbal service ID filter.
        limit: Maximum number of prior incident memories to return (1 to 10).

    Returns:
        Structured JSON payload with matched historical incident records.
    """
    with traced_span(
        "memory.recall_prior_incidents",
        attributes={"query": query, "service.id": service_id or "all"},
    ):
        matches = await DEFAULT_MEMORY_STORE.search_memories(
            query=query,
            service_id=service_id,
            limit=limit,
        )
        return {
            "status": "ok",
            "query": redact_text(query),
            "total_matches": len(matches),
            "memories": matches,
        }
