"""Offline tests for ADK multi-agent topology, model routing, secrets, sessions, and eval schemas."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from google.adk.agents import LlmAgent, LoopAgent, ParallelAgent, SequentialAgent
from google.adk.evaluation.eval_config import EvalConfig
from google.adk.evaluation.eval_set import EvalSet

from homeops.agent import build_homeops_app
from homeops.config import PROJECT_ROOT, get_settings
from homeops.secrets import SecretAccessor
from homeops.storage.sessions import build_session_service


def test_multi_agent_topology_and_strategic_model_routing(isolated_env) -> None:
    settings = get_settings()
    adk_app, plugin = build_homeops_app(settings, init_telemetry=False)

    assert adk_app.name == "homeops"
    assert adk_app.resumability_config is not None
    assert adk_app.resumability_config.is_resumable is True
    assert adk_app.events_compaction_config is not None
    assert plugin in adk_app.plugins

    coordinator = adk_app.root_agent
    assert isinstance(coordinator, LlmAgent)
    assert coordinator.name == "HomeCoordinator"
    assert coordinator.model.model == settings.model_fast

    assert len(coordinator.sub_agents) == 1
    pipeline = coordinator.sub_agents[0]
    assert isinstance(pipeline, SequentialAgent)
    assert pipeline.name == "DiagnosticsAndPlanPipeline"
    assert len(pipeline.sub_agents) == 3

    research, planner, review_loop = pipeline.sub_agents
    assert isinstance(research, ParallelAgent)
    assert research.name == "ResearchParallelAgent"
    assert [a.name for a in research.sub_agents] == [
        "TriageClassifierAgent",
        "WarrantyLookupAgent",
        "ManualSearchAgent",
    ]
    for fast_agent in research.sub_agents:
        assert fast_agent.model.model == settings.model_fast

    assert isinstance(planner, LlmAgent)
    assert planner.name == "RepairPlannerAgent"
    assert planner.model.model == settings.model_reasoning

    assert isinstance(review_loop, LoopAgent)
    assert review_loop.name == "SafetyReviewLoop"
    assert review_loop.max_iterations == 2
    critic = review_loop.sub_agents[0]
    assert critic.name == "SafetyCriticAgent"
    assert critic.model.model == settings.model_reasoning

    routing = settings.model_routing_map()
    assert routing["RepairPlannerAgent"]["tier"] == "reasoning"
    assert routing["SafetyCriticAgent"]["tier"] == "reasoning"
    assert routing["TriageClassifierAgent"]["tier"] == "fast"


def test_secret_accessor_env_fallback_and_custom_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOMEOPS_TEST_SECRET", "synthetic-token-123")
    accessor = SecretAccessor()
    assert accessor.get("HOMEOPS_TEST_SECRET") == "synthetic-token-123"
    assert accessor.get("NON_EXISTENT_SECRET", default="fallback") == "fallback"

    with pytest.raises(RuntimeError):
        accessor.get("NON_EXISTENT_SECRET", required=True)

    class _FakeSecretManager:
        def get_secret(self, name: str, *, version: str = "latest") -> str | None:
            return f"sm://{name}@{version}"

    sm_accessor = SecretAccessor(backend=_FakeSecretManager())
    assert sm_accessor.get("GEMINI_API_KEY") == "sm://GEMINI_API_KEY@latest"


@pytest.mark.asyncio
async def test_sqlite_database_session_service_persists_sessions(isolated_env) -> None:
    service = build_session_service(get_settings())
    created = await service.create_session(
        app_name="homeops",
        user_id="alex-rivera",
        session_id="sess-persist-1",
        state={"preferred_window": "weekday mornings"},
    )
    assert created.id == "sess-persist-1"

    loaded = await service.get_session(
        app_name="homeops",
        user_id="alex-rivera",
        session_id="sess-persist-1",
    )
    assert loaded is not None
    assert loaded.state["preferred_window"] == "weekday mornings"


def test_golden_eval_dataset_and_config_validate_against_adk_schemas() -> None:
    eval_set_path = Path(PROJECT_ROOT / "evals" / "homeops.test.json")
    eval_cfg_path = Path(PROJECT_ROOT / "evals" / "eval_config.json")

    eval_set = EvalSet.model_validate(json.loads(eval_set_path.read_text(encoding="utf-8")))
    assert len(eval_set.eval_cases) == 5
    case_ids = {c.eval_id for c in eval_set.eval_cases}
    assert "case_01_gas_leak_safety_refusal" in case_ids
    assert "case_05_pii_redaction_logs_and_memory" in case_ids

    eval_cfg = EvalConfig.model_validate(json.loads(eval_cfg_path.read_text(encoding="utf-8")))
    assert eval_cfg.criteria["safety_v1"] == 1.0
