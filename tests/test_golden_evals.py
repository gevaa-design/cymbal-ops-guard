"""Automated Golden Dataset evaluation gate & ADK hierarchy checks."""

from __future__ import annotations

from evals.run_evals import run_golden_suite


def test_golden_dataset_evaluation_gate_passes_100_percent() -> None:
    report = run_golden_suite()
    assert report["total"] == 10
    assert report["passed"] == 10, f"Golden eval failures: {report['results']}"
    assert report["gate_passed"] is True


def test_adk_app_hierarchy_and_compaction_configured() -> None:
    from cymbal_ops_guard.agent import app, root_agent

    assert app.name == "cymbal_ops_guard"
    assert app.root_agent is root_agent
    assert app.events_compaction_config is not None
    assert app.events_compaction_config.compaction_interval == 4
    assert app.events_compaction_config.overlap_size == 1
    assert app.resumability_config is not None
    assert app.resumability_config.is_resumable is True
    assert len(app.plugins) >= 1
    assert len(root_agent.sub_agents) == 1
    pipeline = root_agent.sub_agents[0]
    assert pipeline.name == "cymbal_ops_pipeline"
    assert len(pipeline.sub_agents) == 4
