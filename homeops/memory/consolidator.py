"""Asynchronous non-blocking memory extraction & consolidation pipeline."""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass

from homeops.observability.pii import PiiRedactor, get_pii_redactor
from homeops.observability.tracing import get_tracer
from homeops.storage.db import HomeOpsDB, get_db

logger = logging.getLogger("homeops.memory.consolidator")


@dataclass(frozen=True)
class ExtractedFact:
    """Durable homeowner preference or household spec candidate."""

    category: str
    fact_key: str
    fact_value: str
    confidence: float = 0.9


_EXTRACTION_RULES: list[tuple[str, str, re.Pattern[str]]] = [
    (
        "equipment_spec",
        "hvac_filter_size",
        re.compile(r"\b(\d{2}x\d{2}x\d(?:\s+MERV[-\s]?\d{1,2})?)\b", re.IGNORECASE),
    ),
    (
        "scheduling_preference",
        "preferred_visit_window",
        re.compile(
            r"\b((?:weekday|weekend|monday|tuesday|wednesday|thursday|friday)\s+"
            r"(?:morning|afternoon|evening)s?(?:\s+visits?)?(?:\s+only)?)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "contractor_preference",
        "preferred_plumber",
        re.compile(
            r"(?i)(?:preferred|favorite|always\s+use)\s+plumber(?:\s+is)?\s+([A-Z][A-Za-z&\s]{2,40})"
        ),
    ),
    (
        "contractor_preference",
        "preferred_hvac_vendor",
        re.compile(
            r"(?i)(?:preferred|favorite|always\s+use)\s+hvac(?:\s+(?:vendor|company|tech))?(?:\s+is)?\s+([A-Z][A-Za-z&\s]{2,40})"
        ),
    ),
    (
        "homeowner_profile",
        "diy_comfort_level",
        re.compile(
            r"(?i)\b(comfortable\s+with\s+(?:basic|light|advanced)\s+diy|"
            r"prefer(?:s)?\s+(?:hiring\s+a\s+pro|licensed\s+contractors?)|no\s+diy)\b"
        ),
    ),
]


def extract_durable_facts(text: str) -> list[ExtractedFact]:
    """Extract structured durable household facts from scrubbed conversation text."""
    facts: list[ExtractedFact] = []
    seen_keys: set[tuple[str, str]] = set()
    for category, fact_key, pattern in _EXTRACTION_RULES:
        match = pattern.search(text)
        if match:
            value = match.group(1).strip().rstrip(".,;")
            if value and (category, fact_key) not in seen_keys:
                seen_keys.add((category, fact_key))
                facts.append(
                    ExtractedFact(
                        category=category,
                        fact_key=fact_key,
                        fact_value=value,
                        confidence=0.92,
                    )
                )
    return facts


class AsyncMemoryConsolidator:
    """Schedules non-blocking background memory extraction tasks with graceful flush."""

    def __init__(
        self,
        *,
        db: HomeOpsDB | None = None,
        redactor: PiiRedactor | None = None,
    ) -> None:
        self._db = db
        self._redactor = redactor or get_pii_redactor()
        self._tasks: set[asyncio.Task[list[dict]]] = set()

    def _resolve_db(self) -> HomeOpsDB:
        return self._db if self._db is not None else get_db()

    @property
    def pending_count(self) -> int:
        return len(self._tasks)

    def schedule_turn_consolidation(
        self,
        *,
        session_id: str,
        user_text: str,
        assistant_text: str = "",
    ) -> asyncio.Task[list[dict]]:
        """Fire-and-forget async extraction via asyncio.create_task so user response isn't blocked."""
        task = asyncio.create_task(
            self._consolidate(
                session_id=session_id,
                user_text=user_text,
                assistant_text=assistant_text,
            ),
            name=f"homeops-memory-{session_id}",
        )
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def _consolidate(
        self,
        *,
        session_id: str,
        user_text: str,
        assistant_text: str,
    ) -> list[dict]:
        tracer = get_tracer("homeops.memory")
        with tracer.start_as_current_span("memory.consolidate") as span:
            span.set_attribute("homeops.session_id", session_id)
            # Yield once so scheduling returns immediately to the caller
            await asyncio.sleep(0)

            # Route ALL memory source material through PiiRedactor before extraction & storage
            clean_user = self._redactor.redact_text(user_text)
            clean_assistant = self._redactor.redact_text(assistant_text)
            combined = f"{clean_user}\n{clean_assistant}".strip()

            db = self._resolve_db()
            facts = extract_durable_facts(combined)
            stored: list[dict] = []
            for fact in facts:
                safe_value = self._redactor.redact_text(fact.fact_value)
                safe_excerpt = self._redactor.redact_text(clean_user[:400])
                row = db.upsert_memory(
                    session_id=session_id,
                    category=fact.category,
                    fact_key=fact.fact_key,
                    fact_value=safe_value,
                    confidence=fact.confidence,
                    source_excerpt=safe_excerpt,
                )
                stored.append(row)

            # Always record a redacted session interaction note if PII was scrubbed without
            # matching a specialized fact, keeping preference context searchable safely.
            if not stored and clean_user:
                safe_excerpt = self._redactor.redact_text(clean_user[:400])
                row = db.upsert_memory(
                    session_id=session_id,
                    category="session_note",
                    fact_key=f"latest_note_{session_id}",
                    fact_value=safe_excerpt,
                    confidence=0.75,
                    source_excerpt=safe_excerpt,
                )
                stored.append(row)

            span.set_attribute("homeops.memories_persisted", len(stored))
            logger.info(
                "memory_consolidated",
                extra={
                    "event": "memory_consolidation_complete",
                    "session_id": session_id,
                    "metadata": {
                        "persisted_count": len(stored),
                        "fact_keys": [item["fact_key"] for item in stored],
                    },
                },
            )
            return stored

    async def flush(self, timeout_seconds: float = 5.0) -> int:
        """Await all in-flight background memory tasks cleanly during shutdown."""
        if not self._tasks:
            return 0
        pending = list(self._tasks)
        done, _ = await asyncio.wait(pending, timeout=timeout_seconds)
        return len(done)
