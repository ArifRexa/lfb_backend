"""Compression layer — shrinks raw agent outputs to feed into downstream steps.

Uses the FAST model. Caches by content hash via Django cache to avoid repeat
LLM calls on identical content.
"""

import hashlib
import logging
from typing import Optional

from django.core.cache import cache

from ai_agents.agents.base import get_llm
from ai_agents.observability.invoke import invoke_with_trace
from ai_agents.observability.metadata import resolve_model, resolve_provider
from ai_agents.observability.traceable import tag_cache_hit

logger = logging.getLogger(__name__)

CACHE_TTL_SEC = 60 * 60 * 6  # 6h
CACHE_PREFIX = "bravo:summary:"


SYSTEM_PROMPT = """Compress the agent output below into a dense brief for a
downstream agent. Preserve:
- IDs, codes, names, numbers, dates
- Errors or blockers
- Action items / pending decisions

Drop:
- Greetings, restating the question, formatting fluff, repeated context

Output plain text, ≤200 tokens, no markdown headers."""


def _hash(text: str, max_tokens: int) -> str:
    h = hashlib.sha256(f"{max_tokens}|{text}".encode("utf-8")).hexdigest()
    return CACHE_PREFIX + h[:32]


def summarize_for_context(
    text: str, max_tokens: int = 200, *, use_cache: bool = True
) -> str:
    """Return a compressed brief of `text`. Returns input unchanged if short enough."""
    if not text or len(text) < 400:  # ~100 tokens — already small
        return text

    key = _hash(text, max_tokens)
    if use_cache:
        cached: Optional[str] = cache.get(key)
        if cached is not None:
            logger.debug("[summarizer] cache hit %s", key[-8:])
            tag_cache_hit(
                "bravo_summarize_llm",
                resolve_model(fast=True),
                provider=resolve_provider(),
            )
            return cached

    try:
        llm = get_llm(fast=True, temperature=0.0, max_tokens=max_tokens)
        result = invoke_with_trace(
            llm,
            f"{SYSTEM_PROMPT}\n\nAGENT OUTPUT:\n{text}",
            operation_name="bravo_summarize",
            agent_name="summarizer",
            phase="llm",
            fast=True,
        )
        summary = getattr(result, "content", str(result)).strip()
    except Exception as exc:
        logger.warning("[summarizer] LLM failed, returning truncated input: %s", exc)
        summary = text[: max_tokens * 4] + "…"

    if use_cache:
        cache.set(key, summary, CACHE_TTL_SEC)
    return summary
