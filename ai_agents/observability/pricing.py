"""
Static model pricing for cost estimation when LangSmith has no rate card.

Prices are USD per 1M tokens unless noted. Update PRICING_TABLE_VERSION when
rates change. Sources: provider public pricing pages (Apr 2026 baseline).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

PRICING_TABLE_VERSION = "2026-04-01"

# Conservative token estimates for cache-savings (router / summarizer).
CACHE_ESTIMATE_TOKENS: dict[str, tuple[int, int]] = {
    "bravo_route_llm": (800, 200),
    "bravo_summarize_llm": (1200, 300),
}


@dataclass(frozen=True)
class ModelPricing:
    input_per_million: float
    output_per_million: float = 0.0
    embedding_per_million: Optional[float] = None


# Keys are normalized lowercase model ids.
MODEL_PRICING: dict[str, ModelPricing] = {
    "gpt-4o": ModelPricing(input_per_million=2.50, output_per_million=10.00),
    "gpt-4o-mini": ModelPricing(input_per_million=0.15, output_per_million=0.60),
    "text-embedding-3-small": ModelPricing(
        input_per_million=0.02,
        embedding_per_million=0.02,
    ),
    "claude-sonnet-4-6": ModelPricing(input_per_million=3.00, output_per_million=15.00),
    "claude-haiku-4-5": ModelPricing(input_per_million=0.80, output_per_million=4.00),
    "claude-opus-4-7": ModelPricing(input_per_million=15.00, output_per_million=75.00),
}


def _normalize_model(model: str) -> str:
    return (model or "").strip().lower()


def get_model_pricing(model: str) -> Optional[ModelPricing]:
    return MODEL_PRICING.get(_normalize_model(model))


def estimate_cost(
    provider: str,
    model: str,
    input_tokens: int = 0,
    output_tokens: int = 0,
    *,
    embedding_tokens: int = 0,
) -> Optional[float]:
    """Return estimated USD cost or None if model is unknown."""
    pricing = get_model_pricing(model)
    if not pricing:
        return None

    cost = 0.0
    if embedding_tokens and pricing.embedding_per_million is not None:
        cost += (embedding_tokens / 1_000_000) * pricing.embedding_per_million
    if input_tokens:
        cost += (input_tokens / 1_000_000) * pricing.input_per_million
    if output_tokens:
        cost += (output_tokens / 1_000_000) * pricing.output_per_million
    return round(cost, 8) if cost else 0.0


def estimate_cost_avoided(
    model: str,
    input_tokens: int,
    output_tokens: int,
    *,
    provider: str = "openai",
) -> Optional[float]:
    """Estimated cost saved on cache hit (same math as estimate_cost)."""
    return estimate_cost(provider, model, input_tokens, output_tokens)


def cache_avoided_for_operation(operation_name: str, model: str, *, provider: str = "openai") -> Optional[float]:
    """Use static per-operation token estimates for cache savings metadata."""
    est = CACHE_ESTIMATE_TOKENS.get(operation_name)
    if not est:
        est = (800, 200)
    return estimate_cost_avoided(model, est[0], est[1], provider=provider)
