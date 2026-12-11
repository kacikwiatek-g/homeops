"""Specialist ADK LlmAgent factories with explicit Flash vs. Pro strategic model routing."""

from __future__ import annotations

from google.adk.agents import LlmAgent
from google.adk.models import Gemini
from google.adk.tools import exit_loop

from homeops.config import HomeOpsSettings, get_settings
from homeops.prompts.constitution import (
    MANUAL_SEARCH_INSTRUCTION,
    REPAIR_PLANNER_INSTRUCTION,
    SAFETY_CRITIC_INSTRUCTION,
    TRIAGE_CLASSIFIER_INSTRUCTION,
    WARRANTY_LOOKUP_INSTRUCTION,
)
from homeops.tools.registry import build_toolset


def create_triage_classifier_agent(settings: HomeOpsSettings | None = None) -> LlmAgent:
    """Fast Flash classifier identifying trade, urgency, and DIY vs. life-safety risk."""
    cfg = settings or get_settings()
    return LlmAgent(
        name="TriageClassifierAgent",
        model=Gemini(model=cfg.model_fast),
        description="Classifies home maintenance trade, urgency, and emergency/DIY risk.",
        instruction=TRIAGE_CLASSIFIER_INSTRUCTION,
        output_key="triage_summary",
    )


def create_warranty_lookup_agent(settings: HomeOpsSettings | None = None) -> LlmAgent:
    """Fast Flash specialist querying household inventory and active warranty coverage."""
    cfg = settings or get_settings()
    return LlmAgent(
        name="WarrantyLookupAgent",
        model=Gemini(model=cfg.model_fast),
        description="Checks registered appliances and active/expired warranty coverage.",
        instruction=WARRANTY_LOOKUP_INSTRUCTION,
        tools=build_toolset(["list_registered_appliances", "lookup_appliance_warranty"]),
        output_key="warranty_findings",
    )


def create_manual_search_agent(settings: HomeOpsSettings | None = None) -> LlmAgent:
    """Fast Flash specialist searching persistent appliance manuals and seasonal tasks."""
    cfg = settings or get_settings()
    return LlmAgent(
        name="ManualSearchAgent",
        model=Gemini(model=cfg.model_fast),
        description="Searches synthetic appliance manuals and checks overdue seasonal tasks.",
        instruction=MANUAL_SEARCH_INSTRUCTION,
        tools=build_toolset(["search_appliance_manuals", "list_overdue_seasonal_tasks"]),
        output_key="manual_findings",
    )


def create_repair_planner_agent(settings: HomeOpsSettings | None = None) -> LlmAgent:
    """Pro reasoning agent synthesizing DIY vs. warranty vs. licensed contractor plan."""
    cfg = settings or get_settings()
    return LlmAgent(
        name="RepairPlannerAgent",
        model=Gemini(model=cfg.model_reasoning),
        description=(
            "Synthesizes DIY vs. warranty claim vs. contractor recommendations, compares "
            "quotes, checks open slots, and proposes exact tool actions."
        ),
        instruction=REPAIR_PLANNER_INSTRUCTION,
        tools=build_toolset(
            [
                "compare_contractor_quotes",
                "list_contractor_open_slots",
                "book_contractor_visit",
                "submit_warranty_claim",
                "order_replacement_part",
                "create_maintenance_reminder",
                "log_completed_repair",
            ]
        ),
        output_key="repair_plan",
    )


def create_safety_critic_agent(settings: HomeOpsSettings | None = None) -> LlmAgent:
    """Pro reasoning self-eval critic verifying policy, grounding, budget, and safety rules."""
    cfg = settings or get_settings()
    return LlmAgent(
        name="SafetyCriticAgent",
        model=Gemini(model=cfg.model_reasoning),
        description=(
            "Reviews drafted repair plans for policy compliance, factual grounding, "
            "HITL/budget rules, and life-safety boundaries before finalizing."
        ),
        instruction=SAFETY_CRITIC_INSTRUCTION,
        tools=[exit_loop],
        output_key="safety_verdict",
    )
