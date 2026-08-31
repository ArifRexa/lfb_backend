"""Cheap LLM classifier: decides if a query needs full planning or single-agent routing.

Uses the FAST model (Haiku / gpt-4o-mini). Structured output via Pydantic.
"""

import logging
from typing import List

from ai_agents.agents.base import get_llm
from ai_agents.observability.invoke import invoke_with_trace
from ai_agents.schemas.plan import IntentClassification

logger = logging.getLogger(__name__)


SYSTEM_PROMPT = """You classify business assistant queries to decide routing strategy.

Output strict JSON matching the IntentClassification schema.

Rules:
- "simple"  = one agent can fully answer (e.g. "show project C001", "find client Acme")
- "multi_domain" = needs 2+ READ lookups across domains, all read-only
  Examples:
    "Find unpaid invoices for Acme AND list their open projects"  -> multi_domain
    "Summarize everything about client X"                          -> multi_domain
    "Compare PO X to invoice Y"                                    -> multi_domain

CRITICAL: needs_plan = true ONLY when ALL of these hold:
- complexity is multi_domain
- the query is READ-ONLY (show/list/find/summarize/compare)
- it touches 2+ distinct agents

If the query asks to CREATE / UPDATE / DELETE / SEND / DRAFT / ASSIGN
anything, set needs_plan=false and complexity="simple" (single-agent route
is safer for writes). Writes NEVER get planned.

Keep `domains` to agent names you actually believe are required."""


class IntentClassifier:
    """One-shot classifier. Call .classify(query, agent_names) -> IntentClassification."""

    def __init__(self) -> None:
        self.llm = get_llm(fast=True, temperature=0.0, max_tokens=300)
        self.structured = self.llm.with_structured_output(IntentClassification)

    def classify(self, query: str, agent_names: List[str]) -> IntentClassification:
        prompt = (
            f"{SYSTEM_PROMPT}\n\n"
            f"Available agents: {', '.join(sorted(agent_names))}\n\n"
            f"User query:\n{query}"
        )
        try:
            result = invoke_with_trace(
                self.structured,
                prompt,
                operation_name="bravo_classify_intent",
                agent_name="intent_classifier",
                phase="llm",
                fast=True,
            )
            logger.debug(
                "[intent_classifier] complexity=%s domains=%s",
                result.complexity,
                result.domains,
            )
            return result
        except Exception as exc:
            logger.warning("[intent_classifier] failed, defaulting to simple: %s", exc)
            return IntentClassification(
                complexity="simple",
                domains=[],
                needs_plan=False,
                reasoning=f"classifier error: {exc}",
            )
