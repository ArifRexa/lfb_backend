"""LangSmith metadata helpers and LangChain RunnableConfig builder."""

from __future__ import annotations

import logging
from typing import Any, Optional

from django.conf import settings

from ai_agents.observability.context import get_trace_context

logger = logging.getLogger(__name__)

MANDATORY_METADATA_KEYS = (
    "session_id",
    "user_id",
    "agent_name",
    "operation_name",
    "provider",
    "model",
)


def resolve_provider() -> str:
    return getattr(settings, "LLM_PROVIDER", "openai").lower()


def resolve_model(*, fast: bool = False) -> str:
    provider = resolve_provider()
    if provider == "anthropic":
        if fast:
            return getattr(settings, "ANTHROPIC_MODEL_FAST", "claude-haiku-4-5")
        return getattr(settings, "ANTHROPIC_MODEL", "claude-sonnet-4-6")
    if fast:
        return getattr(settings, "OPENAI_MODEL_FAST", "gpt-4o-mini")
    return getattr(settings, "OPENAI_MODEL", "gpt-4o-mini")


def build_trace_metadata(
    *,
    operation_name: str,
    agent_name: str,
    provider: Optional[str] = None,
    model: Optional[str] = None,
    session_id: Any = None,
    user_id: Any = None,
    **extra: Any,
) -> dict[str, Any]:
    if not operation_name:
        _handle_missing("operation_name")
    if not agent_name:
        _handle_missing("agent_name")

    ctx = get_trace_context()
    meta: dict[str, Any] = {
        "session_id": session_id if session_id is not None else ctx.get("session_id", "none"),
        "user_id": user_id if user_id is not None else ctx.get("user_id", "system"),
        "agent_name": agent_name,
        "operation_name": operation_name,
        "provider": provider or ctx.get("provider") or resolve_provider(),
        "model": model or ctx.get("model") or resolve_model(fast=ctx.get("fast", False)),
        "environment": getattr(settings, "ENVIRONMENT", "production" if not settings.DEBUG else "development"),
    }
    meta.update(extra)
    return meta


def _handle_missing(field: str) -> None:
    raise ValueError(f"LangSmith trace metadata missing required field: {field}")


def langchain_run_config(
    *,
    run_name: str,
    operation_name: str,
    agent_name: str,
    provider: Optional[str] = None,
    model: Optional[str] = None,
    session_id: Any = None,
    user_id: Any = None,
    tags: Optional[list[str]] = None,
    **extra: Any,
) -> dict[str, Any]:
    metadata = build_trace_metadata(
        operation_name=operation_name,
        agent_name=agent_name,
        provider=provider,
        model=model,
        session_id=session_id,
        user_id=user_id,
        **extra,
    )
    tag_list = list(tags or [])
    tag_list.extend(
        [
            f"agent:{agent_name}",
            f"op:{operation_name}",
            f"provider:{metadata['provider']}",
        ]
    )
    return {
        "run_name": run_name,
        "metadata": metadata,
        "tags": tag_list,
    }
