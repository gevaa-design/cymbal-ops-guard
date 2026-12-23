"""Standard Model Context Protocol (MCP) server exposing Cymbal Ops tools.

Allows any MCP-compatible agent client (ADK ``McpToolset``, MCP Inspector, or
coding harness) to invoke Cymbal Ops Guard's typed read-only diagnostic tools
over standard MCP stdio transport without tight API coupling.

Run locally with MCP Inspector:
    npx @modelcontextprotocol/inspector python -m mcp_server.ops_mcp_server
"""

from __future__ import annotations

from typing import Any

from mcp.server.fastmcp import FastMCP

from cymbal_ops_guard.tools.diagnostics import (
    fetch_service_telemetry,
    lookup_runbook_articles,
)

mcp = FastMCP("cymbal-ops-diagnostics")


@mcp.tool()
def mcp_fetch_service_telemetry(
    service_id: str,
    region: str = "us-central1",
    window_minutes: int = 15,
) -> dict[str, Any]:
    """Fetches SLI metrics and canary status for a synthetic Cymbal Retail service."""
    return fetch_service_telemetry(
        service_id=service_id,
        region=region,
        window_minutes=window_minutes,
    )


@mcp.tool()
def mcp_lookup_runbook_articles(
    query: str,
    service_id: str | None = None,
    max_results: int = 3,
) -> dict[str, Any]:
    """Searches synthetic Cymbal Retail operational runbooks for mitigation steps."""
    return lookup_runbook_articles(
        query=query,
        service_id=service_id,
        max_results=max_results,
    )


if __name__ == "__main__":
    mcp.run()
