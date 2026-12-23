"""Strategic model routing configuration (Gemini Flash vs. Gemini Pro).

Routes latency-sensitive, high-volume tasks (triage classification, runbook
lookup, formatting, and execution dispatch) to Gemini Flash, while reserving
Gemini Pro for multi-signal Root-Cause Analysis (RCA) and remediation quality
critique where deep reasoning accuracy directly impacts blast radius.
"""

from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class ModelRoutingConfig:
    """Centralized model routing policy for all Cymbal Ops Guard sub-agents."""

    fast_model: str = "gemini-2.5-flash"
    reasoning_model: str = "gemini-2.5-pro"

    @classmethod
    def from_env(cls) -> ModelRoutingConfig:
        return cls(
            fast_model=os.getenv("CYMBAL_FAST_MODEL", "gemini-2.5-flash"),
            reasoning_model=os.getenv("CYMBAL_REASONING_MODEL", "gemini-2.5-pro"),
        )

    def model_for_role(self, role: str) -> str:
        """Maps an agent role to its designated Gemini model tier.

        Args:
            role: Logical agent role (``coordinator``, ``triage``, ``rca``,
                ``remediation_planner``, ``quality_critic``, ``execution``,
                ``compaction_summarizer``).

        Returns:
            Model identifier string.
        """
        pro_roles = {"rca", "remediation_planner", "quality_critic"}
        if role in pro_roles:
            return self.reasoning_model
        return self.fast_model
