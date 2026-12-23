# Cymbal Ops Guard

**Synthetic Day-2 Operations Triage & Change-Guard Multi-Agent System (Google ADK)**

Cymbal Ops Guard is a synthetic multi-agent system built with **Google Agent Development Kit (ADK-Python)** for the fictional **Cymbal Retail** microservices platform. It automates incident intake, SLI telemetry correlation, runbook-grounded Root-Cause Analysis (RCA), self-evaluated remediation planning, and **Human-in-the-Loop (HITL) gated** incident escalation and canary rollbacks.

> **Synthetic Demo Notice:** Every service, metric, log line, and runbook in this repository is 100% fictional toy data. No real credentials, API keys, or production data exist in this repository.

---

## Architecture Overview

```mermaid
flowchart TD
    User([SRE Operator]) --> Guard[before_model_safety_callback\nPrompt Injection & Exfiltration Screen]
    Guard --> Coord[Coordinator Agent\nGemini Flash]

    Coord -->|Read-only status / lookup| ReadTools[Typed Read Tools & MCP Server\nfetch_service_telemetry / lookup_runbook_articles]
    Coord -->|Active incident / rollback| Pipe[SequentialAgent: cymbal_ops_pipeline]

    subgraph Pipe [Deterministic 4-Stage Incident Pipeline]
        Triage[1. Triage Agent\nGemini Flash\nRunbooks + Async Memory] --> RCA[2. RCA Specialist\nGemini Pro\nSLIs + Artifact Offload]
        RCA --> Loop[3. LoopAgent: Remediation & Self-Eval\nPlanner Pro <-> Quality Critic Pro]
        Loop -->|Score >= 4/5| Exec[4. Execution Guard Agent\nGemini Flash\nHITL Confirmation + Async Memory Save]
    end

    Exec -->|request_confirmation| HITL{Human Operator\nApprove / Reject}
    ReadTools -.-> Offload[(Artifact Offload Store)]
    Pipe -.-> Session[(SQLite / Vertex AI Sessions\n+ EventsCompactionConfig)]
    Pipe -.-> Obs[OpsTelemetryPlugin\nJSON Intent/Outcome Logs + OTel + PII Redactor]
```

---

## Core Design Highlights

### Multi-Agent Orchestration & Model Tiering
- **Hybrid Control Flow ([agent.py](cymbal_ops_guard/agent.py)):** A root Coordinator `LlmAgent` answers quick read-only status checks directly while delegating active degradations to a deterministic 4-stage `SequentialAgent` (`triage_agent -> rca_specialist -> remediation_critique_loop -> execution_guard_agent`). Inside stage 3, a `LoopAgent` pairs a remediation planner with a self-evaluation critic (`approve_plan_and_exit` requires score >= 4/5)
- **Strategic Flash vs. Pro Routing ([models.py](cymbal_ops_guard/config/models.py)):** Latency-sensitive intake, memory lookups, and dispatch run on `gemini-2.5-flash`; deep multi-signal RCA and plan critique run on `gemini-2.5-pro`
- **Explicit HITL & Idempotency ([remediation.py](cymbal_ops_guard/tools/remediation.py)):** Configured with ADK `ResumabilityConfig(is_resumable=True)`. SEV-1 incident paging (`create_critical_incident`) and all production canary rollbacks (`execute_canary_rollback`) pause via `tool_context.request_confirmation(...)` and enforce SHA-256 idempotency keys

### Typed Tools, Guided Recovery & MCP
- **Strict JSON Contracts ([contracts.py](cymbal_ops_guard/schemas/contracts.py)):** All tool payloads and agent handoffs validate against Pydantic v2 models (`TelemetryResponse`, `RunbookSearchResponse`, `IncidentTicketResponse`, `RollbackResponse`, `TriageSummary`, `RootCauseReport`)
- **Action-Specific Tools & Guided Errors ([diagnostics.py](cymbal_ops_guard/tools/diagnostics.py)):** Invalid inputs return structured `ToolErrorPayload` objects (`error_code`, `recovery_hint`, `retryable`, `valid_options`) instead of raw exceptions so the model self-corrects cleanly
- **MCP Tool Server ([ops_mcp_server.py](mcp_server/ops_mcp_server.py)):** Exposes Cymbal Ops read-only diagnostic tools over standard Model Context Protocol (`FastMCP`) for MCP Inspector and external agent clients

### Context Engineering, Sessions & Async Memory
- **System Constitution ([constitution.py](cymbal_ops_guard/constitution.py)):** Shared versioned safety constitution (`v1.0.0`) placed in a cache-friendly static prefix across all agents
- **Context Compaction & Artifact Offload:** ADK `App` runs sliding-window `EventsCompactionConfig(compaction_interval=4, overlap_size=1)`, while `offload_large_payload` writes verbose (>2 KB) synthetic logs to artifact storage and passes only a concise summary + `artifact://` reference to the model
- **Persistent Sessions & Async Memory ([sessions.py](cymbal_ops_guard/memory/sessions.py), [memory_store.py](cymbal_ops_guard/memory/memory_store.py)):** Uses `DatabaseSessionService` (SQLite) locally and `VertexAiSessionService` in GCP Standard Mode, paired with non-blocking async incident memory persistence (`asyncio.create_task`, `VertexAiMemoryBankService` in prod, SQLite locally)

### Security Guardrails & Observability
- **Deterministic Callbacks ([safety.py](cymbal_ops_guard/guardrails/safety.py)):** `before_model_safety_callback` screens prompt injections and secret-exfiltration attempts; `before_tool_policy_callback` enforces service/tool allowlists; includes Vertex AI Model Armor hook
- **Active PII & Secret Redaction ([pii_redactor.py](cymbal_ops_guard/observability/pii_redactor.py)):** Recursively scrubs emails, phone numbers, SSNs, credit cards, IPv4 addresses, Bearer tokens, API keys, and sensitive dict fields before any log, trace span, or memory write
- **Structured JSON Intent/Outcome Logs & OpenTelemetry ([logging.py](cymbal_ops_guard/observability/logging.py), [tracing.py](cymbal_ops_guard/observability/tracing.py), [telemetry_plugin.py](cymbal_ops_guard/observability/telemetry_plugin.py)):** App-wide `OpsTelemetryPlugin` (`BasePlugin`) logs explicit `intent` prior to execution and `outcome` + `latency_ms` afterward in Cloud Logging JSON format correlated with OpenTelemetry spans (`CloudTraceSpanExporter` on GCP)

### Evaluation, Infrastructure & CI/CD
- **Golden Dataset Evaluation Suite ([golden_dataset.json](evals/golden_dataset.json), [run_evals.py](evals/run_evals.py)):** 10 deterministic regression cases covering telemetry offload, guided error recovery, runbook grounding, HITL pauses/approvals, prompt-injection defense, PII redaction, and critic quality gating
- **Terraform IaC & Secret Manager ([infra/](infra/main.tf), [secrets.py](cymbal_ops_guard/config/secrets.py)):** Provisions required GCP APIs, least-privilege runtime service account, GCS staging bucket, Artifact Registry, and Secret Manager containers with zero hardcoded keys
- **Automated CI Gate ([ci.yml](.github/workflows/ci.yml)):** Runs `ruff`, hardcoded-key scan, `pytest`, Golden Dataset evals, and `terraform validate` on every push and PR

---

## Quick Start

```bash
# Install dependencies (Python 3.11+)
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

# Run unit tests + 10-case Golden Dataset evaluation gate (hermetic, no API key required)
pytest
python -m evals.run_evals

# Optional: run interactive ADK agent locally with Express Mode key
cp .env.example .env   # add GOOGLE_API_KEY locally
adk web .
```

See [SPEC.md](SPEC.md) for Architecture Decision Records and Gherkin acceptance scenarios, and [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) for Terraform and `uvx google-agents-cli` deployment steps.
