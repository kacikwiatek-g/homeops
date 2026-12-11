"""Offline tests for history compaction and async non-blocking memory consolidation."""

from __future__ import annotations

import pytest

from homeops.memory.compaction import (
    ConversationTurn,
    SlidingWindowCompactor,
    build_adk_compaction_config,
)
from homeops.memory.consolidator import AsyncMemoryConsolidator
from homeops.storage.db import get_db


def test_adk_compaction_config_matches_sdk(isolated_env) -> None:
    cfg = build_adk_compaction_config()
    assert cfg.token_threshold == 16000
    assert cfg.event_retention_size == 6
    assert cfg.summarizer is not None


def test_sliding_window_compactor_caps_turns_tokens_and_redacts_pii(isolated_env) -> None:
    compactor = SlidingWindowCompactor(max_turns=3, max_tokens=80)
    turns = [
        ConversationTurn(
            role="user",
            content="I live at 123 Maple Street, Springfield, IL 62704 and my gate code is 4829#.",
            turn_index=1,
        ),
        ConversationTurn(
            role="assistant",
            content="Noted! I will help check your furnace filter and seasonal schedule right away.",
            turn_index=2,
        ),
        ConversationTurn(
            role="user",
            content="My phone is 555-0142 and email alex.rivera@example.test for scheduling.",
            turn_index=3,
        ),
        ConversationTurn(
            role="assistant",
            content="Checking AquaShine DW400 warranty coverage and manual for error E24.",
            turn_index=4,
        ),
        ConversationTurn(
            role="user",
            content="Great, please compare dishwasher quotes under $300.",
            turn_index=5,
        ),
    ]

    result = compactor.compact(turns)
    assert result.did_compact is True
    assert len(result.retained_turns) <= 3
    assert result.compacted_turn_count >= 2
    assert "123 Maple Street" not in result.running_summary
    assert "4829#" not in result.running_summary
    assert "[REDACTED_ADDRESS]" in result.running_summary
    assert "[REDACTED_GATE_CODE]" in result.running_summary


@pytest.mark.asyncio
async def test_async_memory_consolidation_is_non_blocking_and_pii_safe(isolated_env) -> None:
    db = get_db()
    consolidator = AsyncMemoryConsolidator(db=db)

    task = consolidator.schedule_turn_consolidation(
        session_id="sess-mem-01",
        user_text=(
            "Remember our furnace uses a 16x25x1 MERV-13 filter and we want weekday morning visits only. "
            "Our preferred plumber is Riverbend Plumbing. I am comfortable with basic DIY. "
            "Address is 123 Maple Street, Springfield, IL 62704, gate code 4829#, "
            "phone 555-0142, email alex.rivera@example.test."
        ),
        assistant_text="Saved your HVAC filter and weekday morning scheduling preferences.",
    )
    # Scheduled asynchronously via create_task without blocking immediately
    assert consolidator.pending_count == 1
    assert not task.done()

    flushed = await consolidator.flush(timeout_seconds=5.0)
    assert flushed == 1
    assert consolidator.pending_count == 0

    stored = db.list_memories()
    by_key = {row["fact_key"]: row for row in stored}
    assert "hvac_filter_size" in by_key
    assert "16x25x1 MERV-13" in by_key["hvac_filter_size"]["fact_value"]
    assert "preferred_visit_window" in by_key
    assert "preferred_plumber" in by_key
    assert "diy_comfort_level" in by_key

    # Zero raw PII may persist anywhere in stored memories
    serialized_all = " ".join(f"{row['fact_value']} {row['source_excerpt']}" for row in stored)
    for raw_secret in (
        "123 Maple Street",
        "4829#",
        "555-0142",
        "alex.rivera@example.test",
    ):
        assert raw_secret not in serialized_all
    assert "[REDACTED_ADDRESS]" in serialized_all
    assert "[REDACTED_GATE_CODE]" in serialized_all
    assert "[REDACTED_PHONE]" in serialized_all
    assert "[REDACTED_EMAIL]" in serialized_all
