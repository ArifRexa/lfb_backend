"""@traceable decorator factory with mandatory metadata and redaction."""

from __future__ import annotations

import asyncio
import functools
import logging
from typing import Any, Callable, Optional

from django.conf import settings

from ai_agents.observability.metadata import build_trace_metadata
from ai_agents.observability.redaction import process_trace_inputs, process_trace_outputs

logger = logging.getLogger(__name__)


def trace_llm_operation(
    operation_name: str,
    agent_name: str,
    *,
    default_provider: Optional[str] = None,
    default_model: Optional[str] = None,
) -> Callable:
    """Decorator wrapping langsmith.traceable with required metadata and redaction."""

    def decorator(fn: Callable) -> Callable:
        try:
            from langsmith import traceable
        except ImportError:

            @functools.wraps(fn)
            def _noop(*args, **kwargs):
                return fn(*args, **kwargs)

            return _noop

        redact_pii = getattr(settings, "LANGSMITH_REDACT_PII", False)

        def _attach_metadata(kwargs: dict) -> None:
            meta = build_trace_metadata(
                operation_name=operation_name,
                agent_name=agent_name,
                provider=kwargs.pop("trace_provider", None) or default_provider,
                model=kwargs.pop("trace_model", None) or default_model,
                session_id=kwargs.pop("trace_session_id", None),
                user_id=kwargs.pop("trace_user_id", None),
            )
            try:
                from langsmith.run_helpers import get_current_run_tree

                run = get_current_run_tree()
                if run:
                    run.extra = run.extra or {}
                    run.extra.setdefault("metadata", {}).update(meta)
            except Exception:
                pass

        if asyncio.iscoroutinefunction(fn):

            @traceable(
                name=operation_name,
                process_inputs=lambda inputs: process_trace_inputs(inputs, redact_pii=redact_pii),
                process_outputs=lambda outputs: process_trace_outputs(outputs, redact_pii=redact_pii),
            )
            @functools.wraps(fn)
            async def async_wrapper(*args, **kwargs):
                _attach_metadata(kwargs)
                return await fn(*args, **kwargs)

            return async_wrapper

        @traceable(
            name=operation_name,
            process_inputs=lambda inputs: process_trace_inputs(inputs, redact_pii=redact_pii),
            process_outputs=lambda outputs: process_trace_outputs(outputs, redact_pii=redact_pii),
        )
        @functools.wraps(fn)
        def sync_wrapper(*args, **kwargs):
            _attach_metadata(kwargs)
            return fn(*args, **kwargs)

        return sync_wrapper

    return decorator


def tag_cache_hit(operation_name: str, model: str, *, provider: Optional[str] = None) -> None:
    """Record cache savings on the current LangSmith run."""
    from ai_agents.observability.pricing import cache_avoided_for_operation

    avoided = cache_avoided_for_operation(operation_name, model, provider=provider or "openai")
    extra_meta: dict[str, Any] = {
        "cache_hit": True,
        "cost_source": "cache_savings_estimate",
    }
    if avoided is not None:
        extra_meta["estimated_cost_avoided_usd"] = avoided

    try:
        from langsmith.run_helpers import get_current_run_tree

        run = get_current_run_tree()
        if run:
            run.extra = run.extra or {}
            run.extra.setdefault("metadata", {}).update(extra_meta)
    except Exception:
        logger.debug("Could not tag cache_hit on current run", exc_info=True)
