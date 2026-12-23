"""Persistent session service factory (SQLite Database / Vertex AI / InMemory).

Ensures multi-turn conversation state survives restarts and horizontal scaling:
- ``vertex_ai`` (Standard Mode): Uses ``VertexAiSessionService`` on Agent Engine.
- ``sqlite`` (Default Local): Uses ADK ``DatabaseSessionService`` backed by SQLite.
- ``memory`` (Hermetic Tests): Uses ``InMemorySessionService``.
"""

from __future__ import annotations

import os
from typing import Any


def create_session_service(
    *,
    backend: str | None = None,
    db_url: str | None = None,
    project: str | None = None,
    location: str | None = None,
    agent_engine_id: str | None = None,
) -> Any:
    """Instantiates the configured ADK session persistence backend.

    Args:
        backend: Explicit backend (``sqlite``, ``vertex_ai``, or ``memory``).
            Defaults to ``CYMBAL_SESSION_BACKEND`` env var (or ``sqlite``).
        db_url: SQLAlchemy connection URL for ``DatabaseSessionService``.
        project: GCP project ID for ``VertexAiSessionService``.
        location: GCP region for ``VertexAiSessionService``.
        agent_engine_id: Vertex AI Agent Engine resource ID.

    Returns:
        An initialized ADK ``BaseSessionService`` instance.
    """
    selected = (
        backend
        or os.getenv("CYMBAL_SESSION_BACKEND", "")
        or (
            "vertex_ai"
            if os.getenv("GOOGLE_GENAI_USE_VERTEXAI", "False").lower() == "true"
            and os.getenv("AGENT_ENGINE_ID")
            else "sqlite"
        )
    ).strip().lower()

    if selected == "vertex_ai":
        from google.adk.sessions import VertexAiSessionService

        return VertexAiSessionService(
            project=project or os.getenv("GOOGLE_CLOUD_PROJECT"),
            location=location or os.getenv("GOOGLE_CLOUD_LOCATION", "us-central1"),
            agent_engine_id=agent_engine_id or os.getenv("AGENT_ENGINE_ID"),
        )

    if selected == "sqlite":
        from google.adk.sessions import DatabaseSessionService

        resolved_url = db_url or os.getenv(
            "CYMBAL_SESSION_DB_URL",
            "sqlite+aiosqlite:///./cymbal_ops_sessions.db",
        )
        return DatabaseSessionService(db_url=resolved_url)

    from google.adk.sessions import InMemorySessionService

    return InMemorySessionService()
