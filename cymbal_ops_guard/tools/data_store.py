"""Synthetic Cymbal Retail operations data store for hermetic demos & tests.

Contains strictly fictional retail microservices, metrics, runbooks, and an
in-memory idempotent ledger for incident tickets and canary rollbacks.
Zero real or customer data is stored anywhere in this module.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

VALID_REGIONS: tuple[str, ...] = ("us-central1", "us-east1", "europe-west1")

SYNTHETIC_SERVICES: dict[str, dict[str, Any]] = {
    "checkout-api": {
        "region_defaults": "us-central1",
        "error_rate_pct": 6.8,
        "p99_latency_ms": 1480,
        "qps": 1240,
        "saturation_cpu_pct": 87.5,
        "active_canary_version": "v2.14.0-canary",
        "last_good_version": "v2.13.4",
        "slo_breached": True,
        "recent_deploy_id": "dep-2026-1223-094",
        "downstream_dependencies": ["payment-gateway", "inventory-cache"],
        "log_summary": (
            "Spike in HTTP 503 and connection pool exhaustion starting 9m after "
            "canary rollout v2.14.0-canary; pool timeout raised from 200ms to 1500ms."
        ),
        "raw_log_lines": 180,
    },
    "inventory-cache": {
        "region_defaults": "us-central1",
        "error_rate_pct": 0.4,
        "p99_latency_ms": 42,
        "qps": 3950,
        "saturation_cpu_pct": 48.2,
        "active_canary_version": "v1.9.2",
        "last_good_version": "v1.9.2",
        "slo_breached": False,
        "recent_deploy_id": "dep-2026-1220-011",
        "downstream_dependencies": ["catalog-db"],
        "log_summary": "Nominal cache hit ratio (98.4%); zero eviction storms observed.",
        "raw_log_lines": 12,
    },
    "payment-gateway": {
        "region_defaults": "us-east1",
        "error_rate_pct": 2.9,
        "p99_latency_ms": 920,
        "qps": 680,
        "saturation_cpu_pct": 74.1,
        "active_canary_version": "v4.3.0-canary",
        "last_good_version": "v4.2.9",
        "slo_breached": True,
        "recent_deploy_id": "dep-2026-1223-088",
        "downstream_dependencies": ["fraud-scorer", "ledger-writer"],
        "log_summary": (
            "Elevated upstream TLS handshake retries from v4.3.0-canary workers "
            "under peak checkout burst."
        ),
        "raw_log_lines": 140,
    },
    "search-recommender": {
        "region_defaults": "europe-west1",
        "error_rate_pct": 0.1,
        "p99_latency_ms": 115,
        "qps": 2110,
        "saturation_cpu_pct": 52.0,
        "active_canary_version": "v3.1.0",
        "last_good_version": "v3.1.0",
        "slo_breached": False,
        "recent_deploy_id": "dep-2026-1219-004",
        "downstream_dependencies": ["catalog-db"],
        "log_summary": "Healthy serving latency and recall metrics across all shards.",
        "raw_log_lines": 10,
    },
}

SYNTHETIC_RUNBOOKS: tuple[dict[str, Any], ...] = (
    {
        "article_id": "RB-101",
        "title": "Checkout API Connection Pool Exhaustion & Canary Rollback",
        "service_id": "checkout-api",
        "severity_trigger": "SEV-1 when error_rate_pct > 5.0 or p99 > 1200ms",
        "recommended_checks": [
            "Verify recent canary deploy ID within last 30 minutes",
            "Confirm inventory-cache is healthy to rule out downstream cascade",
            "Request HITL approval and roll back canary to last_good_version",
        ],
        "rollback_safe": True,
        "citation_uri": "gs://cymbal-synthetic-runbooks/rb-101-checkout-canary.md",
    },
    {
        "article_id": "RB-204",
        "title": "Payment Gateway TLS Handshake Retries During Peak Load",
        "service_id": "payment-gateway",
        "severity_trigger": "SEV-1/SEV-2 when error_rate_pct > 2.0",
        "recommended_checks": [
            "Check cipher suite regression in active canary release",
            "Inspect fraud-scorer downstream timeouts before scaling pods",
            "Create SEV-2 incident and confirm rollback with payments on-call",
        ],
        "rollback_safe": True,
        "citation_uri": "gs://cymbal-synthetic-runbooks/rb-204-payment-tls.md",
    },
    {
        "article_id": "RB-309",
        "title": "Inventory Cache Eviction Storm Mitigation",
        "service_id": "inventory-cache",
        "severity_trigger": "SEV-2 when cache hit ratio drops below 90%",
        "recommended_checks": [
            "Inspect hot-key skew in synthetic flash-sale SKUs",
            "Enable read-through rate limiting before scaling cache nodes",
        ],
        "rollback_safe": False,
        "citation_uri": "gs://cymbal-synthetic-runbooks/rb-309-cache-evictions.md",
    },
)


def generate_synthetic_raw_logs(service_id: str, line_count: int) -> str:
    """Generates a deterministic synthetic log blob for artifact-offload demos."""
    lines = [
        (
            f"2026-12-23T12:00:{i % 60:02d}Z level=ERROR service={service_id} "
            f"req_id=req-{i:05d} msg='upstream_pool_timeout latency_ms={1100 + (i % 450)}'"
        )
        for i in range(line_count)
    ]
    return "\n".join(lines)


@dataclass
class SyntheticOpsLedger:
    """In-memory idempotent state store for created incidents and rollbacks."""

    incidents_by_key: dict[str, dict[str, Any]] = field(default_factory=dict)
    rollbacks_by_key: dict[str, dict[str, Any]] = field(default_factory=dict)
    _incident_seq: int = 1000
    _rollback_seq: int = 5000

    def next_incident_id(self) -> str:
        self._incident_seq += 1
        return f"INC-{self._incident_seq}"

    def next_rollback_id(self) -> str:
        self._rollback_seq += 1
        return f"RBK-{self._rollback_seq}"

    def reset(self) -> None:
        self.incidents_by_key.clear()
        self.rollbacks_by_key.clear()
        self._incident_seq = 1000
        self._rollback_seq = 5000


OPS_LEDGER = SyntheticOpsLedger()
