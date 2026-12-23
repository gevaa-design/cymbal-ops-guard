"""ADK Multi-Agent Application Definition for Cymbal Ops Guard.

Exports:
- ``root_agent``: Coordinator LlmAgent orchestrating read-only queries and the
  full 4-stage ``cymbal_ops_pipeline`` (Triage -> RCA -> Self-Eval Critique Loop
  -> HITL-Gated Execution).
- ``app``: ADK ``App`` configured with ``EventsCompactionConfig``,
  ``ResumabilityConfig(is_resumable=True)`` for HITL pause/resume, and
  ``OpsTelemetryPlugin`` for structured JSON intent/outcome logs and OTel spans.
"""

from __future__ import annotations

import asyncio
import os

from dotenv import load_dotenv
from google.adk.agents import LlmAgent, LoopAgent, SequentialAgent
from google.adk.apps.app import App, EventsCompactionConfig, ResumabilityConfig
from google.adk.runners import Runner

from cymbal_ops_guard.config.models import ModelRoutingConfig
from cymbal_ops_guard.config.secrets import bootstrap_runtime_credentials
from cymbal_ops_guard.constitution import (
    COORDINATOR_INSTRUCTION,
    EXECUTION_GUARD_INSTRUCTION,
    QUALITY_CRITIC_INSTRUCTION,
    RCA_AGENT_INSTRUCTION,
    REMEDIATION_PLANNER_INSTRUCTION,
    TRIAGE_AGENT_INSTRUCTION,
)
from cymbal_ops_guard.guardrails.safety import (
    before_model_safety_callback,
    before_tool_policy_callback,
)
from cymbal_ops_guard.memory.memory_store import (
    create_adk_memory_service,
    recall_prior_incidents,
    save_incident_memory,
)
from cymbal_ops_guard.memory.sessions import create_session_service
from cymbal_ops_guard.observability.telemetry_plugin import OpsTelemetryPlugin
from cymbal_ops_guard.observability.tracing import configure_tracing
from cymbal_ops_guard.tools.diagnostics import (
    fetch_service_telemetry,
    lookup_runbook_articles,
)
from cymbal_ops_guard.tools.remediation import (
    approve_plan_and_exit,
    create_critical_incident,
    execute_canary_rollback,
)

load_dotenv()
configure_tracing()
_MODEL_CONFIG = ModelRoutingConfig.from_env()


def build_agent_hierarchy(
    model_config: ModelRoutingConfig | None = None,
) -> tuple[LlmAgent, App]:
    """Constructs the multi-agent ADK topology and hardened App wrapper."""
    models = model_config or ModelRoutingConfig.from_env()

    triage_agent = LlmAgent(
        name="triage_agent",
        model=models.model_for_role("triage"),
        description=(
            "Fast intake classifier that looks up runbooks and prior incident "
            "memories to classify service severity."
        ),
        instruction=TRIAGE_AGENT_INSTRUCTION,
        tools=[lookup_runbook_articles, recall_prior_incidents],
        output_key="triage_summary",
        before_model_callback=before_model_safety_callback,
        before_tool_callback=before_tool_policy_callback,
    )

    rca_specialist = LlmAgent(
        name="rca_specialist",
        model=models.model_for_role("rca"),
        description=(
            "Deep reasoning specialist (Pro tier) that analyzes telemetry SLIs, "
            "downstream dependencies, and canary regressions."
        ),
        instruction=RCA_AGENT_INSTRUCTION,
        tools=[fetch_service_telemetry, lookup_runbook_articles],
        output_key="rca_report",
        before_model_callback=before_model_safety_callback,
        before_tool_callback=before_tool_policy_callback,
    )

    remediation_planner = LlmAgent(
        name="remediation_planner",
        model=models.model_for_role("remediation_planner"),
        description="Drafts evidence-backed mitigation and rollback plans.",
        instruction=REMEDIATION_PLANNER_INSTRUCTION,
        output_key="remediation_plan",
        before_model_callback=before_model_safety_callback,
    )

    quality_critic = LlmAgent(
        name="quality_critic",
        model=models.model_for_role("quality_critic"),
        description=(
            "Self-evaluation critic that grades remediation plans against the "
            "safety constitution and exits the loop only once score >= 4/5."
        ),
        instruction=QUALITY_CRITIC_INSTRUCTION,
        tools=[approve_plan_and_exit],
        output_key="critique_feedback",
        before_model_callback=before_model_safety_callback,
        before_tool_callback=before_tool_policy_callback,
    )

    remediation_critique_loop = LoopAgent(
        name="remediation_critique_loop",
        description=(
            "Iterative generator-critic refinement loop validating remediation "
            "plans against telemetry evidence and HITL safety rules."
        ),
        sub_agents=[remediation_planner, quality_critic],
        max_iterations=3,
    )

    execution_guard_agent = LlmAgent(
        name="execution_guard_agent",
        model=models.model_for_role("execution"),
        description=(
            "Executes approved incident tickets and HITL-gated canary rollbacks "
            "and persists post-incident lessons asynchronously."
        ),
        instruction=EXECUTION_GUARD_INSTRUCTION,
        tools=[
            create_critical_incident,
            execute_canary_rollback,
            save_incident_memory,
        ],
        output_key="execution_outcome",
        before_model_callback=before_model_safety_callback,
        before_tool_callback=before_tool_policy_callback,
    )

    cymbal_ops_pipeline = SequentialAgent(
        name="cymbal_ops_pipeline",
        description=(
            "Deterministic 4-stage incident response workflow: Triage -> RCA -> "
            "Remediation Self-Eval Loop -> HITL-Gated Execution."
        ),
        sub_agents=[
            triage_agent,
            rca_specialist,
            remediation_critique_loop,
            execution_guard_agent,
        ],
    )

    coordinator = LlmAgent(
        name="cymbal_ops_guard_coordinator",
        model=models.model_for_role("coordinator"),
        description=(
            "Root Day-2 operations coordinator routing quick status queries "
            "directly and delegating active incidents to cymbal_ops_pipeline."
        ),
        instruction=COORDINATOR_INSTRUCTION,
        tools=[
            fetch_service_telemetry,
            lookup_runbook_articles,
            recall_prior_incidents,
        ],
        sub_agents=[cymbal_ops_pipeline],
        before_model_callback=before_model_safety_callback,
        before_tool_callback=before_tool_policy_callback,
    )

    telemetry_plugin = OpsTelemetryPlugin(name="cymbal_ops_telemetry")
    adk_app = App(
        name="cymbal_ops_guard",
        root_agent=coordinator,
        plugins=[telemetry_plugin],
        events_compaction_config=EventsCompactionConfig(
            compaction_interval=4,
            overlap_size=1,
        ),
        resumability_config=ResumabilityConfig(is_resumable=True),
    )
    return coordinator, adk_app


root_agent, app = build_agent_hierarchy(_MODEL_CONFIG)


def create_runner(
    *,
    session_backend: str | None = None,
) -> Runner:
    """Creates a production-configured ADK Runner with persistent sessions & memory."""
    bootstrap_runtime_credentials()
    session_service = create_session_service(backend=session_backend)
    memory_service = create_adk_memory_service()
    return Runner(
        app=app,
        session_service=session_service,
        memory_service=memory_service,
    )


async def run_single_turn(
    prompt: str,
    *,
    user_id: str = "sre-operator",
    session_id: str = "demo-session-001",
) -> list[str]:
    """Runs one conversational turn through the persistent ADK Runner."""
    from google.genai import types

    runner = create_runner(session_backend=os.getenv("CYMBAL_SESSION_BACKEND", "sqlite"))
    session = await runner.session_service.get_session(
        app_name=app.name,
        user_id=user_id,
        session_id=session_id,
    )
    if session is None:
        await runner.session_service.create_session(
            app_name=app.name,
            user_id=user_id,
            session_id=session_id,
        )

    outputs: list[str] = []
    content = types.Content(role="user", parts=[types.Part.from_text(text=prompt)])
    async for event in runner.run_async(
        user_id=user_id,
        session_id=session_id,
        new_message=content,
    ):
        if event.content and event.content.parts:
            for part in event.content.parts:
                if getattr(part, "text", None):
                    outputs.append(part.text)
    return outputs


def main() -> None:
    """CLI entrypoint for quick synthetic triage demo."""
    sample_prompt = (
        "Checkout-api in us-central1 is seeing high 503 errors after the latest "
        "canary deploy. Diagnose root cause and prepare safe mitigation."
    )
    replies = asyncio.run(run_single_turn(sample_prompt))
    for chunk in replies:
        print(chunk)


if __name__ == "__main__":
    main()
