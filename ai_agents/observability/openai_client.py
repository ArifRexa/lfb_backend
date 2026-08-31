"""Central OpenAI client factory with optional LangSmith wrap_openai."""

from __future__ import annotations

from functools import lru_cache
from typing import TYPE_CHECKING

from django.conf import settings

if TYPE_CHECKING:
    from openai import OpenAI


@lru_cache(maxsize=1)
def get_openai_client() -> "OpenAI":
    from openai import OpenAI

    api_key = getattr(settings, "OPENAI_API_KEY", None)
    if not api_key:
        raise ValueError("OPENAI_API_KEY is not configured")

    client = OpenAI(api_key=api_key)

    if getattr(settings, "LANGSMITH_TRACING", False) and getattr(settings, "LANGSMITH_API_KEY", ""):
        try:
            from langsmith.wrappers import wrap_openai

            client = wrap_openai(client)
        except ImportError:
            pass

    return client


def reset_openai_client_cache() -> None:
    get_openai_client.cache_clear()
