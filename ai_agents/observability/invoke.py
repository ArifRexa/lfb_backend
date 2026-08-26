"""Helpers for LangChain model.invoke with trace metadata."""

from __future__ import annotations

from typing import Any, Optional

from ai_agents.observability.metadata import langchain_run_config, resolve_model, resolve_provider


def invoke_with_trace(
    llm: Any,
    messages: Any,
    *,
    operation_name: str,
    agent_name: str,
    phase: str = "llm",
    provider: Optional[str] = None,
    model: Optional[str] = None,
    fast: bool = False,
    **extra_metadata: Any,
) -> Any:
    """Invoke a LangChain chat model with mandatory LangSmith run config."""
    op = f"{operation_name}_{phase}" if phase else operation_name
    config = langchain_run_config(
        run_name=op,
        operation_name=op,
        agent_name=agent_name,
        provider=provider or resolve_provider(),
        model=model or resolve_model(fast=fast),
        **extra_metadata,
    )
    return llm.invoke(messages, config=config)
