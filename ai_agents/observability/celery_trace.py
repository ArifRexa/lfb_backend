"""Celery task tracing helpers."""

from __future__ import annotations

from functools import wraps
from typing import Callable

from ai_agents.observability.context import set_trace_context
from ai_agents.observability.traceable import trace_llm_operation


def trace_celery_llm_task(operation_name: str, agent_name: str) -> Callable:
    """Compose LangSmith trace + Celery context metadata for LLM-backed tasks."""

    def decorator(fn: Callable) -> Callable:
        traced = trace_llm_operation(operation_name, agent_name)(fn)

        @wraps(fn)
        def wrapper(*args, **kwargs):
            bound = args[0] if args and hasattr(args[0], "request") else None
            task_id = getattr(getattr(bound, "request", None), "id", None)
            task_name = getattr(wrapper, "name", operation_name)
            set_trace_context(
                session_id="none",
                user_id="system",
                celery_task_id=str(task_id) if task_id else None,
                celery_task_name=task_name,
            )
            return traced(*args, **kwargs)

        return wrapper

    return decorator
