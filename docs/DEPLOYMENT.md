# Deployment & Operations Guide

Cymbal Ops Guard supports **Local Express Mode** (fast prototyping with `GOOGLE_API_KEY`) and **Google Cloud Standard Mode** (Vertex AI Agent Runtime, Agent Engine Sessions & Memory Bank, Cloud Trace, Cloud Logging, and Secret Manager).

---

## 1. Local Development (Express Mode)

```bash
# 1. Create an isolated Python 3.11+ environment
uv venv && source .venv/bin/activate
uv pip install -e ".[dev]"

# 2. Configure local environment variables (never commit .env)
cp .env.example .env
# Edit .env and set GOOGLE_API_KEY (keep GOOGLE_GENAI_USE_VERTEXAI=False)

# 3. Verify tests, lint, and Golden Dataset evaluation gate
ruff check cymbal_ops_guard mcp_server evals tests
pytest
python -m evals.run_evals

# 4. Run interactively via ADK Web Playground or CLI
adk web .
# or single-turn CLI smoke test:
python -m cymbal_ops_guard.agent
```

### Testing the Companion MCP Tool Server Locally
```bash
npx @modelcontextprotocol/inspector python -m mcp_server.ops_mcp_server
```

---

## 2. Provisioning GCP Infrastructure (Terraform IaC)

`infra/` provisions all required APIs, a least-privilege runtime service account, a GCS staging bucket, an Artifact Registry repository, and Secret Manager secret containers.

```bash
cd infra
cp terraform.tfvars.example terraform.tfvars
# Update terraform.tfvars with your synthetic sandbox project_id and region

terraform init
terraform fmt -check -recursive
terraform validate
terraform plan -out=tfplan
terraform apply tfplan
```

Populate Secret Manager values out-of-band (never store secrets in Terraform state or Git):

```bash
printf '%s' "$SYNTHETIC_PAGER_TOKEN" | \
  gcloud secrets versions add cymbal-ops-guard-pager-token --data-file=-
```

---

## 3. Deploying to Vertex AI Agent Runtime via `agents-cli`

Install or invoke `google-agents-cli` using `uvx`:

```bash
# Authenticate ADC against your sandbox GCP project
gcloud auth login --update-adc
gcloud config set project "$GOOGLE_CLOUD_PROJECT"

# Export Vertex AI Standard Mode variables
export GOOGLE_GENAI_USE_VERTEXAI=True
export GOOGLE_CLOUD_PROJECT="your-synthetic-gcp-project-id"
export GOOGLE_CLOUD_LOCATION="us-central1"
export CYMBAL_SESSION_BACKEND="vertex_ai"
export CYMBAL_MEMORY_BACKEND="vertex_ai"
export CYMBAL_ENABLE_CLOUD_TRACE="True"

# Initialize Agents CLI skills & deploy to Vertex AI Agent Runtime
uvx google-agents-cli setup
uvx google-agents-cli deploy \
  --project "$GOOGLE_CLOUD_PROJECT" \
  --region "$GOOGLE_CLOUD_LOCATION" \
  --display-name "cymbal-ops-guard"
```

---

## 4. 3-Phase CI/CD Promotion Funnel
1. **Phase 1 - Pre-Merge CI (`.github/workflows/ci.yml`):** Runs `ruff` lint, static hardcoded-key scan, `pytest`, the **10-case Golden Dataset eval gate** (`python -m evals.run_evals`), and `terraform validate`
2. **Phase 2 - Staging CD:** Deploys tagged build to staging Agent Runtime with `CYMBAL_ENABLE_CLOUD_TRACE=True` for smoke testing and latency/cost profiling
3. **Phase 3 - Production Rollout (HITL Gate):** Requires explicit engineer approval after staging eval sign-off, rolling out with canary traffic and immediate rollback on SLO regression
