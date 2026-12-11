"""History compaction: ADK EventsCompactionConfig + unit-testable sliding-window compactor."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from google.adk.apps.app import EventsCompactionConfig
from google.adk.apps.llm_event_summarizer import LlmEventSummarizer
from google.adk.models import Gemini

from homeops.config import HomeOpsSettings, get_settings
from homeops.observability.pii import PiiRedactor, get_pii_redactor


@dataclass(frozen=True)
class ConversationTurn:
    """Lightweight representation of a single dialogue turn for local compaction."""

    role: str
    content: str
    turn_index: int = 0

    @property
    def estimated_tokens(self) -> int:
        # Standard ~4 chars/token heuristic for fast offline budget enforcement
        return max(1, (len(self.content) + 3) // 4)


@dataclass
class CompactionResult:
    """Result returned by SlidingWindowCompactor after bounding context history."""

    running_summary: str
    retained_turns: list[ConversationTurn] = field(default_factory=list)
    compacted_turn_count: int = 0
    total_estimated_tokens: int = 0
    did_compact: bool = False


def _default_extractive_summarizer(
    prior_summary: str,
    evicted_turns: list[ConversationTurn],
) -> str:
    """Deterministic offline rolling summarizer preserving key facts without LLM calls."""
    lines: list[str] = []
    if prior_summary.strip():
        lines.append(prior_summary.strip())

    for turn in evicted_turns:
        snippet = " ".join(turn.content.split())
        if len(snippet) > 140:
            snippet = snippet[:137] + "..."
        lines.append(f"[{turn.role}#{turn.turn_index}] {snippet}")

    combined = " | ".join(lines)
    if len(combined) > 1200:
        combined = combined[-1200:]
    return combined


class SlidingWindowCompactor:
    """Bounds conversation history by both turn count and approximate token budget."""

    def __init__(
        self,
        *,
        max_turns: int = 8,
        max_tokens: int = 2000,
        summarizer: Callable[[str, list[ConversationTurn]], str] | None = None,
        redactor: PiiRedactor | None = None,
    ) -> None:
        if max_turns < 1:
            raise ValueError("max_turns must be >= 1")
        if max_tokens < 32:
            raise ValueError("max_tokens must be >= 32")
        self.max_turns = max_turns
        self.max_tokens = max_tokens
        self._summarizer = summarizer or _default_extractive_summarizer
        self._redactor = redactor or get_pii_redactor()

    def compact(
        self,
        turns: list[ConversationTurn],
        *,
        prior_summary: str = "",
    ) -> CompactionResult:
        """Evict oldest turns until turn-count and token constraints hold, updating summary."""
        if not turns:
            clean_summary = self._redactor.redact_text(prior_summary)
            return CompactionResult(
                running_summary=clean_summary,
                retained_turns=[],
                compacted_turn_count=0,
                total_estimated_tokens=max(0, len(clean_summary) // 4),
                did_compact=False,
            )

        retained = list(turns)
        evicted: list[ConversationTurn] = []

        while len(retained) > self.max_turns:
            evicted.append(retained.pop(0))

        def _window_tokens(window: list[ConversationTurn]) -> int:
            return sum(t.estimated_tokens for t in window)

        while len(retained) > 1 and _window_tokens(retained) > self.max_tokens:
            evicted.append(retained.pop(0))

        if evicted:
            summary_raw = self._summarizer(prior_summary, evicted)
            summary = self._redactor.redact_text(summary_raw)
        else:
            summary = self._redactor.redact_text(prior_summary)

        total_tokens = _window_tokens(retained) + (len(summary) // 4 if summary else 0)
        return CompactionResult(
            running_summary=summary,
            retained_turns=retained,
            compacted_turn_count=len(evicted),
            total_estimated_tokens=total_tokens,
            did_compact=bool(evicted),
        )


def build_adk_compaction_config(
    settings: HomeOpsSettings | None = None,
) -> EventsCompactionConfig:
    """Construct ADK 2.16+ EventsCompactionConfig wired onto the root App."""
    cfg = settings or get_settings()
    return EventsCompactionConfig(
        token_threshold=cfg.compaction_token_threshold,
        event_retention_size=cfg.compaction_event_retention_size,
        summarizer=LlmEventSummarizer(llm=Gemini(model=cfg.model_compaction)),
    )
