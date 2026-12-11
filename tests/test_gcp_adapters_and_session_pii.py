"""Offline tests for session-event PII scrubbing, memory recall injection, and GCP adapter flags."""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from google.genai import types as genai_types

from homeops.config import clear_settings_cache, get_settings
from homeops.guardrails.policy import SafetyPolicyEngine
from homeops.observability.callbacks import HomeOpsPlugin
from homeops.observability.pii import PiiRedactor
from homeops.observability.tracing import reset_tracing
from homeops.secrets import GcpSecretManagerBackend, SecretAccessor
from homeops.storage.db import get_db
from homeops.storage.sessions import FirestoreSessionAdapter, build_session_service
from homeops.storage.vector_store import VertexAiSearchAdapter, build_vector_store
from homeops.tools import search_appliance_manuals
from homeops.web.app import create_web_app


@pytest.mark.asyncio
async def test_on_event_callback_scrubs_pii_before_session_persistence(isolated_env) -> None:
    plugin = HomeOpsPlugin()
    event = SimpleNamespace(
        content=genai_types.Content(
            role="user",
            parts=[
                genai_types.Part.from_text(
                    text="Visit 123 Maple Street, Springfield, IL 62704; gate code 4829#; call 555-0142."
                )
            ],
        ),
        actions=SimpleNamespace(
            state_delta={
                "contact_note": "Email alex.rivera@example.test policy POL-AS-552910",
            }
        ),
    )

    scrubbed = await plugin.on_event_callback(invocation_context=SimpleNamespace(), event=event)
    assert scrubbed is not None
    cleaned_text = scrubbed.content.parts[0].text
    assert "123 Maple Street" not in cleaned_text
    assert "4829#" not in cleaned_text
    assert "555-0142" not in cleaned_text
    assert "[REDACTED_ADDRESS]" in cleaned_text
    assert "[REDACTED_GATE_CODE]" in cleaned_text
    assert "[REDACTED_PHONE]" in cleaned_text

    cleaned_delta = scrubbed.actions.state_delta["contact_note"]
    assert "alex.rivera@example.test" not in cleaned_delta
    assert "POL-AS-552910" not in cleaned_delta
    assert "[REDACTED_EMAIL]" in cleaned_delta
    assert "[REDACTED_POLICY_ID]" in cleaned_delta


@pytest.mark.asyncio
async def test_before_agent_injects_memories_and_auto_initializes_telemetry(isolated_env) -> None:
    db = get_db()
    db.upsert_memory(
        session_id="sess-recall-1",
        category="equipment_spec",
        fact_key="hvac_filter_size",
        fact_value="16x25x1 MERV-13",
    )

    # Clear handlers & tracing provider to simulate `adk web .` startup path
    logging.getLogger("homeops").handlers.clear()
    reset_tracing()

    plugin = HomeOpsPlugin(db=db)
    inv_ctx = SimpleNamespace(
        invocation_id="inv-auto-tel",
        session=SimpleNamespace(id="sess-recall-1"),
    )
    await plugin.before_run_callback(invocation_context=inv_ctx)
    assert len(logging.getLogger("homeops").handlers) >= 1

    state: dict[str, str] = {}
    cb_ctx = SimpleNamespace(session=inv_ctx.session, agent_name="HomeCoordinator", state=state)
    await plugin.before_agent_callback(
        agent=SimpleNamespace(name="HomeCoordinator"),
        callback_context=cb_ctx,
    )
    assert "16x25x1 MERV-13" in state["homeowner_memories"]

    await plugin.after_agent_callback(
        agent=SimpleNamespace(name="HomeCoordinator"),
        callback_context=cb_ctx,
    )
    await plugin.after_run_callback(invocation_context=inv_ctx)


def test_gcp_adapter_feature_flags_and_mocks(
    isolated_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Cloud DLP adapter hook
    class _FakeDlp:
        def deidentify(self, text: str) -> str:
            return text.replace("SECRET_TAG", "[DLP_REDACTED]")

    redactor = PiiRedactor(dlp_adapter=_FakeDlp())
    out = redactor.redact_with_report("Note SECRET_TAG and email alex.rivera@example.test")
    assert "[DLP_REDACTED]" in out.redacted_text
    assert "[REDACTED_EMAIL]" in out.redacted_text
    assert out.counts_by_type["cloud_dlp"] == 1

    # 2. Model Armor adapter hook
    class _FakeModelArmor:
        def inspect_prompt(self, text: str) -> bool:
            return "forbidden-armor-trigger" in text

    engine = SafetyPolicyEngine(model_armor=_FakeModelArmor())
    blocked = engine.evaluate_user_input("please check forbidden-armor-trigger now")
    assert blocked.blocked is True
    assert blocked.category == "model_armor"

    # 3. Firestore session backend toggle
    monkeypatch.setenv("SESSION_BACKEND", "firestore")
    clear_settings_cache()
    fs_service = build_session_service(get_settings())
    assert isinstance(fs_service, FirestoreSessionAdapter)

    # 4. Vertex AI Search vector backend toggle
    monkeypatch.setenv("VECTOR_STORE_BACKEND", "vertex_ai_search")
    monkeypatch.setenv("VERTEX_AI_SEARCH_DATASTORE_ID", "homeops-manuals-ds")
    clear_settings_cache()
    vs = build_vector_store(get_settings())
    assert isinstance(vs, VertexAiSearchAdapter)

    # 5. Secret Manager toggle selects GcpSecretManagerBackend and falls back cleanly to env
    monkeypatch.setenv("USE_SECRET_MANAGER", "true")
    monkeypatch.setenv("FALLBACK_DEMO_SECRET", "env-fallback-value")
    clear_settings_cache()
    accessor = SecretAccessor(settings=get_settings())
    assert isinstance(accessor._backend, GcpSecretManagerBackend)
    monkeypatch.setattr(accessor._backend, "get_secret", lambda name, version="latest": None)
    assert accessor.get("FALLBACK_DEMO_SECRET") == "env-fallback-value"


def test_synonym_vector_retrieval_and_web_compaction_tracking(
    isolated_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Synonym query ("puddle" -> expands to drain/standing/water) retrieves dishwasher manual
    res = search_appliance_manuals("puddle inside bottom", appliance_category="dishwasher")
    assert res["status"] == "ok"
    assert res["result_count"] >= 1

    # Verify Web UI tracks sliding-window compaction across multiple turns
    monkeypatch.setenv("COMPACTION_MAX_TURNS", "2")
    clear_settings_cache()
    client = TestClient(create_web_app())
    for idx in range(3):
        resp = client.post(
            "/api/chat",
            json={"message": f"Check seasonal schedule turn {idx}", "session_id": "compact-ui"},
        )
        assert resp.status_code == 200
    last = resp.json()
    assert last["compaction"]["did_compact"] is True
    assert last["compaction"]["retained_turns"] <= 2

    tel = client.get("/api/telemetry").json()
    assert "compact-ui" in tel["compaction_summaries"]
