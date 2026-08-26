"""Request-scoped trace context (session, user, agent) for nested LLM calls."""

from __future__ import annotations

from contextvars import ContextVar
from typing import Any

_trace_context: ContextVar[dict[str, Any]] = ContextVar("llm_trace_context", default={})


def get_trace_context() -> dict[str, Any]:
    return dict(_trace_context.get())


def set_trace_context(**kwargs: Any) -> None:
    current = dict(_trace_context.get())
    current.update({k: v for k, v in kwargs.items() if v is not None})
    _trace_context.set(current)


def clear_trace_context() -> None:
    _trace_context.set({})
