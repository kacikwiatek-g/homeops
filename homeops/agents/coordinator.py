"""Multi-agent ADK orchestration topology: Coordinator -> Parallel -> Sequential -> Loop."""

from __future__ import annotations

from google.adk.agents import LlmAgent, LoopAgent, ParallelAgent, SequentialAgent
from google.adk.models import Gemini

from homeops.agents.specialists import (
    create_manual_search_agent,
    create_repair_planner_agent,
    create_safety_critic_agent,
    create_triage_classifier_agent,
    create_warranty_lookup_agent,
)
from homeops.config import HomeOpsSettings, get_settings
from homeops.prompts.constitution import COORDINATOR_INSTRUCTION
from homeops.tools.registry import build_toolset


def create_research_parallel_agent(settings: HomeOpsSettings | None = None) -> ParallelAgent:
    """Concurrent research fan-out: triage, warranty lookup, and manual/maintenance search."""
    cfg = settings or get_settings()
    return ParallelAgent(
        name="ResearchParallelAgent",
        description="Runs triage classification, warranty lookup, and manual search concurrently.",
        sub_agents=[
            create_triage_classifier_agent(cfg),
            create_warranty_lookup_agent(cfg),
            create_manual_search_agent(cfg),
        ],
    )


def create_safety_review_loop(settings: HomeOpsSettings | None = None) -> LoopAgent:
    """Bounded self-evaluation loop (max 2 iterations) wrapping SafetyCriticAgent."""
    cfg = settings or get_settings()
    return LoopAgent(
        name="SafetyReviewLoop",
        description="Self-evaluation critique loop verifying safety, grounding, and budget rules.",
        sub_agents=[create_safety_critic_agent(cfg)],
        max_iterations=2,
    )


def create_diagnostics_and_plan_pipeline(
    settings: HomeOpsSettings | None = None,
) -> SequentialAgent:
    """Sequential diagnostic pipeline: ResearchParallelAgent -> RepairPlannerAgent -> SafetyReviewLoop."""
    cfg = settings or get_settings()
    return SequentialAgent(
        name="DiagnosticsAndPlanPipeline",
        description=(
            "Full multi-step diagnostics, warranty/manual research, contractor quote comparison, "
            "repair planning, and safety critique pipeline."
        ),
        sub_agents=[
            create_research_parallel_agent(cfg),
            create_repair_planner_agent(cfg),
            create_safety_review_loop(cfg),
        ],
    )


def create_home_coordinator(settings: HomeOpsSettings | None = None) -> LlmAgent:
    """Create the root HomeCoordinator routing intent across direct tools and diagnostic pipeline."""
    cfg = settings or get_settings()
    return LlmAgent(
        name="HomeCoordinator",
        model=Gemini(model=cfg.model_fast),
        description=(
            "Root HomeOps concierge routing user intent between quick inventory/reminder "
            "actions, emergency escalations, and full diagnostics/planning."
        ),
        instruction=COORDINATOR_INSTRUCTION,
        tools=build_toolset(
            [
                "list_registered_appliances",
                "list_overdue_seasonal_tasks",
                "create_maintenance_reminder",
                "log_completed_repair",
            ]
        ),
        sub_agents=[create_diagnostics_and_plan_pipeline(cfg)],
    )
