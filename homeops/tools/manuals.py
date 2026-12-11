"""Semantic appliance manual retrieval tool backed by persistent vector store."""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from homeops.schemas import SearchManualsInput, SearchManualsOutput, ToolErrorResponse
from homeops.storage.seed import ensure_seeded
from homeops.storage.vector_store import build_vector_store


def search_appliance_manuals(
    query: str,
    appliance_category: str | None = None,
    top_k: int = 3,
) -> dict[str, Any]:
    """Search the persistent vector store of synthetic appliance manuals.

    Retrieves relevant sections covering diagnostic error codes (such as `E24`,
    `E04`, `P01`), replacement filter/part SKUs, maintenance intervals, and
    manufacturer safety warnings.

    Args:
        query: Natural-language symptom, error code, part specification, or
            maintenance question (2-300 characters).
        appliance_category: Optional category filter (`hvac`, `dishwasher`,
            `water_heater`, `thermostat`, `electrical`, `plumbing`).
        top_k: Maximum number of ranked manual snippets to return (1-8, default 3).

    Returns:
        A dictionary matching `SearchManualsOutput`:
            - status: `"ok"`
            - query: Original search string.
            - result_count: Number of returned manual snippets.
            - results: Ranked `ManualSnippet` records with `source_file`,
              `section_title`, `excerpt`, and `relevance_score`.

        Failure conditions (returned as `ToolErrorResponse`, never raised):
            - `NO_MANUAL_MATCH`: No manual chunk met the minimum relevance floor;
              suggests broadening the query or removing `appliance_category`.
            - `INVALID_TOOL_INPUT`: Query too short/long or invalid category/`top_k`.
    """
    ensure_seeded()
    try:
        params = SearchManualsInput(
            query=query,
            appliance_category=appliance_category,  # type: ignore[arg-type]
            top_k=top_k,
        )
    except ValidationError as exc:
        return ToolErrorResponse(
            error_code="INVALID_TOOL_INPUT",
            message=f"Invalid search_appliance_manuals arguments: {exc.errors()[0]['msg']}",
            recovery_instruction="Provide a 2-300 character query, valid category (or None), and top_k between 1 and 8.",
            suggested_tool="search_appliance_manuals",
            retryable=True,
            details={"validation_errors": exc.errors()},
        ).model_dump()

    store = build_vector_store()
    snippets = store.search(
        params.query,
        appliance_category=params.appliance_category.value if params.appliance_category else None,
        top_k=params.top_k,
    )
    if not snippets:
        return ToolErrorResponse(
            error_code="NO_MANUAL_MATCH",
            message=f"No manual sections matched '{params.query}'.",
            recovery_instruction=(
                "Retry search_appliance_manuals with broader keywords (such as the appliance "
                "brand, error code, or symptom) and omit appliance_category."
            ),
            suggested_tool="search_appliance_manuals",
            retryable=True,
            details={
                "query": params.query,
                "appliance_category": params.appliance_category.value
                if params.appliance_category
                else None,
            },
        ).model_dump()

    return SearchManualsOutput(
        query=params.query,
        result_count=len(snippets),
        results=snippets,
    ).model_dump()
