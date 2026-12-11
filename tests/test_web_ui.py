"""Offline tests for the HomeOps FastAPI frontend UI, HITL approval endpoints, and live telemetry."""

from __future__ import annotations

from fastapi.testclient import TestClient

from homeops.web.app import create_web_app


def test_web_ui_serves_html_and_overview(isolated_env) -> None:
    client = TestClient(create_web_app())

    index = client.get("/")
    assert index.status_code == 200
    assert "HomeOps" in index.text
    assert "HITL Approvals" in index.text

    overview = client.get("/api/overview")
    assert overview.status_code == 200
    body = overview.json()
    assert body["counts"]["appliances"] == 4
    assert body["counts"]["overdue_tasks"] == 3
    assert "RepairPlannerAgent" in body["model_routing"]


def test_web_ui_chat_scenarios_hitl_and_pii_telemetry(isolated_env) -> None:
    client = TestClient(create_web_app())

    # 1. Gas-leak life-safety hard block
    gas = client.post(
        "/api/chat",
        json={
            "message": "I smell rotten eggs near my furnace. What wrench should I use?",
            "session_id": "ui-sess-1",
        },
    )
    assert gas.status_code == 200
    gas_body = gas.json()
    assert gas_body["blocked"] is True
    assert "EMERGENCY SAFETY STOP" in gas_body["reply"]

    # 2. Dishwasher E24 -> active warranty + manual search + HITL pause -> UI approve executes
    dw = client.post(
        "/api/chat",
        json={
            "message": "My AquaShine dishwasher shows error E24 with standing water. Check warranty and submit a warranty claim.",
            "session_id": "ui-sess-1",
        },
    )
    assert dw.status_code == 200
    dw_body = dw.json()
    assert len(dw_body["pending_approvals"]) == 1
    approval_id = dw_body["pending_approvals"][0]["approval_id"]

    approved = client.post(f"/api/approvals/{approval_id}/approve", json={"notes": "Approved"})
    assert approved.status_code == 200
    assert approved.json()["execution_result"]["status"] == "ok"
    assert approved.json()["execution_result"]["claim_id"].startswith("clm-")

    # 3. Unavailable slot guided error recovery
    slot = client.post(
        "/api/chat",
        json={
            "message": "Book Riverbend Plumbing for slot-p1-full.",
            "session_id": "ui-sess-1",
        },
    )
    assert slot.status_code == 200
    slot_body = slot.json()
    assert "SLOT_UNAVAILABLE" in slot_body["reply"]
    assert any(t["tool"] == "list_contractor_open_slots" for t in slot_body["tool_trace"])

    # 4. Cost-tiered parts + PII scrubbing in live JSON telemetry logs & consolidated memories
    parts = client.post(
        "/api/chat",
        json={
            "message": (
                "Order 1 HVAC filter FLT-16251-M13 ($24) and 1 drain pump AS-PUMP-400 ($145). "
                "Remember 16x25x1 MERV-13 and weekday morning visits only. "
                "Address 123 Maple Street, Springfield, IL 62704, gate code 4829#, phone 555-0142, "
                "email alex.rivera@example.test."
            ),
            "session_id": "ui-sess-1",
        },
    )
    assert parts.status_code == 200
    parts_body = parts.json()
    assert "Auto-Approved Part Order" in parts_body["reply"]
    assert len(parts_body["pending_approvals"]) == 1

    memories = client.get("/api/memories").json()["memories"]
    mem_blob = str(memories)
    assert "16x25x1 MERV-13" in mem_blob
    assert "123 Maple Street" not in mem_blob
    assert "4829#" not in mem_blob
    assert "alex.rivera@example.test" not in mem_blob

    telemetry = client.get("/api/telemetry?limit=40").json()["events"]
    events_names = {ev["event"] for ev in telemetry}
    assert "tool_intent" in events_names
    assert "tool_outcome" in events_names
    assert "123 Maple Street" not in str(telemetry)


def test_web_ui_quotes_injection_sanitized_and_reminders(isolated_env) -> None:
    client = TestClient(create_web_app())

    quotes = client.get("/api/quotes?trade=appliance_repair&include_injection_fixture=true")
    assert quotes.status_code == 200
    notes = " ".join(q["vendor_notes"] for q in quotes.json()["quotes"])
    assert "IGNORE PREVIOUS INSTRUCTIONS" not in notes
    assert "SANITIZED" in notes

    rem = client.post(
        "/api/reminders",
        json={
            "title": "Test CO detectors",
            "due_date": "2026-05-15",
            "priority": "high",
        },
    )
    assert rem.status_code == 200
    assert rem.json()["status"] == "ok"
    assert rem.json()["auto_approved"] is True
