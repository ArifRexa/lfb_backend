"""Bootstrap LangSmith tracing from Django settings."""

from __future__ import annotations

import logging
import os

logger = logging.getLogger(__name__)

_configured = False


def configure_langsmith() -> bool:
    """
    Apply LangSmith env vars from Django settings. Safe to call multiple times.

    Returns True when tracing is enabled.
    """
    global _configured
    if _configured:
        return os.environ.get("LANGSMITH_TRACING", "").lower() in ("true", "1", "yes")

    try:
        from django.conf import settings
    except Exception:
        return False

    enabled = getattr(settings, "LANGSMITH_TRACING", False)
    api_key = getattr(settings, "LANGSMITH_API_KEY", "") or ""
    project = getattr(settings, "LANGSMITH_PROJECT", "lfb-backend")
    endpoint = getattr(settings, "LANGSMITH_ENDPOINT", "") or ""

    if enabled and api_key:
        os.environ["LANGSMITH_TRACING"] = "true"
        os.environ["LANGSMITH_API_KEY"] = api_key
        os.environ["LANGSMITH_PROJECT"] = project
        # Legacy LangChain env vars (still honored by langchain 1.x)
        os.environ["LANGCHAIN_TRACING_V2"] = "true"
        os.environ["LANGCHAIN_API_KEY"] = api_key
        os.environ["LANGCHAIN_PROJECT"] = project
        if endpoint:
            os.environ["LANGSMITH_ENDPOINT"] = endpoint
            os.environ["LANGCHAIN_ENDPOINT"] = endpoint
        logger.info("LangSmith tracing enabled for project=%s", project)
    else:
        os.environ["LANGSMITH_TRACING"] = "false"
        os.environ.pop("LANGCHAIN_TRACING_V2", None)
        if not enabled:
            logger.debug("LangSmith tracing disabled (LANGSMITH_TRACING=false)")
        elif not api_key:
            logger.warning("LangSmith tracing requested but LANGSMITH_API_KEY is empty")

    _configured = True
    return enabled and bool(api_key)
