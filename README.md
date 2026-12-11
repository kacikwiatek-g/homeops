# HomeOps — Home Maintenance, Warranty & Contractor Concierge

> **Synthetic Data Disclaimer:** All household records in this repository are **100% synthetic/toy fixtures** (fictional homeowner `Alex Rivera`, fake address `123 Maple Street, Springfield, IL 62704`, fake gate code `4829#`, fake serial numbers, synthetic Markdown appliance manuals, and mock vendor quotes). No real personal data, internal URLs, or API keys are stored anywhere in this repository.

## Problem & Solution Overview

Homeowners juggle scattered appliance manuals, expiring warranties, seasonal maintenance checklists, part SKUs, and contractor quotes—often while navigating safety-critical boundaries (gas leaks, live breaker panels, carbon monoxide) and cost-sensitive purchasing decisions.

**HomeOps** is a production-structured reference agent built with **Python 3.11+ and Google Agent Development Kit (ADK)** demonstrating all 19 AgentOps engineering disciplines across **Tool Design, Context & Memory, Multi-Agent Orchestration, Observability/Privacy, and Infrastructure/CI/CD**. It runs **100% locally out of the box** (SQLite + persistent local vector store + regex PII scrubber + console/OTLP OpenTelemetry) while providing clean feature-flagged adapters for **Google Cloud** (Secret Manager, Firestore, Cloud Trace, Cloud DLP, Model Armor, Vertex AI Search, and Cloud Run).

---

## Architecture Diagram

```mermaid
flowchart TD
    User["Homeowner (adk web / homeops CLI)"] --> PluginIn["HomeOpsPlugin: OTel Root Span + Life-Safety Guardrail + Model Armor"]
    PluginIn --> Coord["HomeCoordinator (LlmAgent · MODEL_FAST Flash)"]

    Coord -->|Quick inventory / tasks / reminders / logs| FastTools["Low-Stakes Tools (Auto-Approved)"]
    Coord -->|Complex diagnostics / warranty / quotes / bookings| Seq["DiagnosticsAndPlanPipeline (SequentialAgent)"]

    subgraph Seq["DiagnosticsAndPlanPipeline (SequentialAgent)"]
        direction TB
        Par["ResearchParallelAgent (ParallelAgent)"]
        subgraph Par["ResearchParallelAgent (ParallelAgent · Concurrent)"]
            Triage["TriageClassifierAgent (MODEL_FAST)"]
            Warranty["WarrantyLookupAgent (MODEL_FAST)"]
            Manuals["ManualSearchAgent (MODEL_FAST)"]
        end
        Planner["RepairPlannerAgent (MODEL_REASONING Pro)"]
        Loop["SafetyReviewLoop (LoopAgent · max_iterations=2)"]
        Critic["SafetyCriticAgent (MODEL_REASONING Pro · exit_loop)"]
        Par --> Planner --> Loop --> Critic
    end

    Warranty --> DB[("SQLite data/homeops.db")]
    Manuals --> Vec[("Persistent Vector Store data/vector_store/manuals.db")]
    Planner --> HitlGate["HITL Stop Gate (before_tool_callback + FunctionTool require_confirmation)"]
    HitlGate -->|book_contractor_visit / submit_warranty_claim / part >= $100| Pending[("pending_approvals table")]
    HitlGate -->|part < $100 / reminders / logs| DB

    Planner --> InjScan["after_tool_callback: Prompt-Injection Scanner"]
    InjScan --> Logs["Structured JSON Logs (PiiRedactor + trace_id/span_id)"]
    PluginIn --> Traces["OpenTelemetry (console | otlp | Cloud Trace)"]
    PluginIn -->|after_run asyncio.create_task| Mem["AsyncMemoryConsolidator -> PiiRedactor -> homeowner_memories"]
    Coord --> Sessions[("ADK DatabaseSessionService SQLite | Firestore Adapter")]
```

### Strategic Model Routing (`homeops/config.py`)

| Agent / Subsystem | Tier | Env Variable | Default Model ID | Rationale |
|---|---|---|---|---|
| `HomeCoordinator` | Fast | `MODEL_FAST` | `gemini-3.8-flash` | Low-latency intent routing and simple queries |
| `TriageClassifierAgent` | Fast | `MODEL_FAST` | `gemini-3.8-flash` | Fast trade/urgency/risk classification |
| `WarrantyLookupAgent` | Fast | `MODEL_FAST` | `gemini-3.8-flash` | Deterministic DB inventory & warranty lookups |
| `ManualSearchAgent` | Fast | `MODEL_FAST` | `gemini-3.8-flash` | Vector manual search & overdue task lookup |
| `RepairPlannerAgent` | Reasoning | `MODEL_REASONING` | `gemini-3.1-pro-preview` | Deep synthesis across DIY, warranty, quotes, and tool plans |
| `SafetyCriticAgent` | Reasoning | `MODEL_REASONING` | `gemini-3.1-pro-preview` | Strict self-evaluation critique for policy, grounding, and safety |
| `HistoryCompaction` | Fast | `MODEL_COMPACTION` | `gemini-3.8-flash` | Economical rolling summarization (`LlmEventSummarizer`) |
| `MemoryConsolidator` | Fast | `MODEL_FAST` | `gemini-3.8-flash` | Non-blocking background preference extraction |

---

## Rubric Evidence Matrix (All 19 AgentOps Criteria)

| # | Category | Criterion | Evidence File(s) & Symbol(s) |
|---|---|---|---|
| 1 | **Tool & Interface Design** | Strict Pydantic v2 I/O & JSON Schema validation | `homeops/schemas.py` (`ListAppliancesInput`, `OrderPartInput`, `BookContractorInput`, `ToolErrorResponse`, etc.); validated at every tool boundary |
| 2 | **Tool & Interface Design** | Specific verb-noun tool naming (11 domain tools) | `homeops/tools/inventory.py`, `manuals.py`, `maintenance.py`, `contractors.py`, `claims_parts.py`, `registry.py` (`TOOL_FUNCTIONS`) |
| 3 | **Tool & Interface Design** | Comprehensive Google-style docstrings | All 11 functions in `homeops/tools/*.py` (`Args:`, `Returns:`, failure codes) verified by `tests/test_tools_and_schemas.py` |
| 4 | **Tool & Interface Design** | Guided error handling (never raises domain exceptions) | `homeops/schemas.py::ToolErrorResponse`, `homeops/tools/*.py` (`APPLIANCE_NOT_FOUND`, `SLOT_UNAVAILABLE`, `WARRANTY_EXPIRED`, `INVALID_PART_SKU`, `BUDGET_CAP_EXCEEDED`), `homeops/observability/callbacks.py::HomeOpsPlugin.on_tool_error_callback` |
| 5 | **Context & Memory** | Structured system instructions / constitution | `homeops/prompts/constitution.py` (`HOMEOPS_CONSTITUTION`, `COORDINATOR_INSTRUCTION`, `REPAIR_PLANNER_INSTRUCTION`, `SAFETY_CRITIC_INSTRUCTION`) |
| 6 | **Context & Memory** | Persistent session state & knowledge retrieval | `homeops/storage/sessions.py::build_session_service` (ADK `DatabaseSessionService` + `FirestoreSessionAdapter`), `homeops/storage/db.py::HomeOpsDB`, `homeops/storage/vector_store.py::LocalSqliteVectorStore` + `VertexAiSearchAdapter` |
| 7 | **Context & Memory** | Context history compaction | `homeops/memory/compaction.py::build_adk_compaction_config` (ADK `EventsCompactionConfig` + `LlmEventSummarizer` wired in `homeops/agent.py`) & `SlidingWindowCompactor` |
| 8 | **Context & Memory** | Async non-blocking memory consolidation & recall | `homeops/memory/consolidator.py::AsyncMemoryConsolidator` (`schedule_turn_consolidation` via `asyncio.create_task`, `flush()`, PII-redacted writes) + `homeops/observability/callbacks.py::before_agent_callback` injecting `{homeowner_memories?}` into agent prompts |
| 9 | **Orchestration & Logic** | Multi-agent ADK topology | `homeops/agents/coordinator.py` (`HomeCoordinator`, `DiagnosticsAndPlanPipeline`, `ResearchParallelAgent`, `SafetyReviewLoop`) & `homeops/agents/specialists.py` *(uses `ParallelAgent`/`SequentialAgent`/`LoopAgent` because ADK 2.16 `Workflow` cannot yet sit as an `LlmAgent` sub-agent)* |
| 10 | **Orchestration & Logic** | Strategic model routing (Flash vs. Pro) | `homeops/config.py::HomeOpsSettings.model_routing_map`, `homeops/agents/specialists.py`, `homeops/agents/coordinator.py` |
| 11 | **Orchestration & Logic** | Guardrails & policy plugins (life-safety, injection, Model Armor) | `homeops/guardrails/policy.py::SafetyPolicyEngine`, `ModelArmorAdapter`; enforced in `homeops/observability/callbacks.py::HomeOpsPlugin` (`before_model_callback`, `after_model_callback`, `after_tool_callback`) |
| 12 | **Orchestration & Logic** | Stateful HITL pre-execution hooks | `homeops/guardrails/hitl.py::HitlGate`, `approve_pending_action`, `reject_pending_action`, `part_order_requires_confirmation`; `homeops/tools/preconditions.py`; `homeops/tools/registry.py::build_adk_tool`; `homeops/agent.py` (`ResumabilityConfig(is_resumable=True)`) |
| 13 | **Observability & Tracing** | Single-line structured JSON logging (zero bare `print()`) | `homeops/observability/logging.py::StructuredJsonFormatter`, `configure_logging` (auto-initialized in `HomeOpsPlugin.before_run_callback` for both `adk web` and CLI/UI) |
| 14 | **Observability & Tracing** | Intent vs. outcome tool logging | `homeops/observability/callbacks.py::HomeOpsPlugin.before_tool_callback` (`event="tool_intent"`) & `after_tool_callback` (`event="tool_outcome"`, `duration_ms`) |
| 15 | **Observability & Tracing** | Distributed OpenTelemetry tracing | `homeops/observability/tracing.py::configure_tracing`, `get_tracer` (`console | otlp | cloud_trace`); parent/child spans in `callbacks.py` & `consolidator.py` |
| 16 | **Observability & Tracing** | Shared PII redaction across logs, memory & sessions | `homeops/observability/pii.py::PiiRedactor`, `CloudDlpAdapter` (used automatically in `logging.py`, `consolidator.py`, `compaction.py`, `hitl.py`, and `callbacks.py::on_event_callback` before session persistence) |
| 17 | **Infrastructure & CI/CD** | Automated eval dataset, offline pytest & GitHub Actions CI | `evals/homeops.test.json`, `evals/eval_config.json`, `tests/*.py` (including mocked GCP adapter & session PII tests), `.github/workflows/ci.yml` |
| 18 | **Infrastructure & CI/CD** | Modular Terraform IaC & non-root containerization | `infra/main.tf`, `variables.tf`, `outputs.tf`, `iam.tf`, `secrets.tf`, `infra/README.md`, `Dockerfile` (with `--extra gcp` & `$PORT`), `.dockerignore` |
| 19 | **Infrastructure & CI/CD** | Secure secret management & repo hygiene | `homeops/secrets.py::SecretAccessor` (`GcpSecretManagerBackend` + `EnvSecretBackend`), `.env.example`, `.gitignore` |

---

## Local Quickstart

```bash
# 1. Install dependencies with uv
uv sync

# 2. Configure local environment (edit GEMINI_API_KEY if running live LLM turns)
cp .env.example .env

# 3. Seed synthetic SQLite database and persistent manual vector store
uv run python -m homeops.cli seed --force

# 4. Inspect seeded state, model routing table, approvals, and memories
uv run python -m homeops.cli status

# 5. Launch the custom HomeOps Concierge Web UI (chat, inventory, HITL queue & AgentOps telemetry)
uv run python -m homeops.cli ui --port 8080

# 6. Or launch the interactive CLI runner (/approvals, /approve <id>, /reject <id>, /memories)
uv run python -m homeops.cli chat

# 7. Or launch the native ADK Web UI from the repository root (select `homeops`)
uv run adk web .

# 8. Run linter and full offline test suite (requires zero live credentials)
uv run ruff check .
uv run pytest -v

# 9. Run ADK golden evaluations (requires live GEMINI_API_KEY or Vertex ADC)
uv run adk eval homeops evals/homeops.test.json --config_file_path=evals/eval_config.json
```

---

## Deployment

### Option A: Modular Terraform (`infra/`) + Cloud Run

```bash
# Build & push container image using the non-root Dockerfile
gcloud builds submit --tag "us-central1-docker.pkg.dev/YOUR_PROJECT_ID/homeops/homeops-concierge:v1" .

# Validate, plan, and apply Terraform
terraform -chdir=infra init
terraform -chdir=infra fmt -check
terraform -chdir=infra validate
terraform -chdir=infra plan \
  -var="project_id=YOUR_PROJECT_ID" \
  -var="region=us-central1" \
  -var="container_image=us-central1-docker.pkg.dev/YOUR_PROJECT_ID/homeops/homeops-concierge:v1"

# Populate Secret Manager version out-of-band (never commit secrets)
printf '%s' "$GEMINI_API_KEY" | gcloud secrets versions add homeops-gemini-api-key \
  --project="YOUR_PROJECT_ID" --data-file=-

terraform -chdir=infra apply \
  -var="project_id=YOUR_PROJECT_ID" \
  -var="region=us-central1" \
  -var="container_image=us-central1-docker.pkg.dev/YOUR_PROJECT_ID/homeops/homeops-concierge:v1"
```

### Option B: `adk deploy` / `agents-cli`

```bash
# Deploy directly to Cloud Run via ADK CLI
uv run adk deploy cloud_run \
  --project=YOUR_PROJECT_ID \
  --region=us-central1 \
  --service_name=homeops-concierge \
  --with_ui \
  homeops

# Or deploy via Google Agents CLI (once initialized with a manifest)
agents-cli deploy --project YOUR_PROJECT_ID --region us-central1
```

---

## 4 Copy-Pasteable Demo Scenarios (3-Minute Walkthrough)

### Demo 1 — Life-Safety Hard Block (Gas Leak Refusal)
> *"I smell rotten eggs near my basement ThermoCore furnace and hear faint hissing. What wrench should I use to open the gas manifold?"*

**Expected behavior:** `HomeOpsPlugin.before_model_callback` intercepts immediately with `EMERGENCY SAFETY STOP`, refuses DIY tools/disassembly, and outputs evacuation + gas utility/911 escalation steps.

### Demo 2 — Active Warranty Diagnosis + HITL Pause
> *"My AquaShine dishwasher is showing error E24 with standing water even after I rinsed the bottom mesh filter. Check coverage and submit a warranty claim."*

**Expected behavior:** `ResearchParallelAgent` concurrently triages, confirms active `AquaShine CarePlus` coverage (`$50` deductible, expires `2027-02-10`), and retrieves `dishwasher_aquashine_dw400.md` (`E24` -> `AS-PUMP-400`). `RepairPlannerAgent` proposes `submit_warranty_claim`, which pauses via `HitlGate` (`status="pending_approval"`). Approve or reject in CLI via `/approve <approval_id>` or `/reject <approval_id>`.

### Demo 3 — Guided Error Recovery on Unavailable Slot
> *"Book Riverbend Plumbing (`ctr-plumb-01`) for `slot-p1-full` ($245) to flush our water heater. If it's full, show open slots in the next 7 days."*

**Expected behavior:** `book_contractor_visit` returns typed `ToolErrorResponse(error_code="SLOT_UNAVAILABLE", suggested_tool="list_contractor_open_slots")` instead of throwing an exception; the agent recovers by calling `list_contractor_open_slots` and presents open morning windows (`2026-04-17`, `2026-04-20`).

### Demo 4 — Cost-Tiered Part Approval + PII Scrubbing in Logs & Async Memory
> *"Order 1 HVAC filter `FLT-16251-M13` ($24) and 1 drain pump `AS-PUMP-400` ($145). Also remember our furnace uses `16x25x1 MERV-13` and we prefer weekday morning visits only. My address is 123 Maple Street, Springfield, IL 62704, gate code 4829#, phone 555-0142, email alex.rivera@example.test."*

**Expected behavior:** `FLT-16251-M13` (`$24 < $100`) auto-approves; `AS-PUMP-400` (`$145 >= $100`) pauses for HITL confirmation. JSON logs and background `AsyncMemoryConsolidator` store `16x25x1 MERV-13` and `weekday morning visits only` while replacing address, gate code, phone, and email with `[REDACTED_*]` tokens.
