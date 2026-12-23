"""Cymbal Ops Guard - Synthetic Multi-Agent Day-2 Operations Assistant."""

from cymbal_ops_guard.constitution import CONSTITUTION_VERSION, SYSTEM_CONSTITUTION

try:
    from cymbal_ops_guard.agent import app, root_agent
except ImportError:  # pragma: no cover - allows importing pure utility submodules
    app = None
    root_agent = None

__all__ = [
    "CONSTITUTION_VERSION",
    "SYSTEM_CONSTITUTION",
    "app",
    "root_agent",
]
