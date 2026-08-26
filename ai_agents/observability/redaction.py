"""Redact sensitive content before sending to LangSmith."""

from __future__ import annotations

import re
from typing import Any

_BASE64_IMAGE_RE = re.compile(
    r"data:image/[^;]+;base64,[A-Za-z0-9+/=\s]{100,}",
    re.IGNORECASE,
)
_API_KEY_RE = re.compile(r"\b(sk-[A-Za-z0-9_-]{10,}|Bearer\s+[A-Za-z0-9._-]+)\b")


def _truncate_text(text: str, limit: int = 500) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n...[truncated {len(text) - limit} chars]"


def redact_value(value: Any, *, redact_pii: bool = False) -> Any:
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        s = _BASE64_IMAGE_RE.sub("[REDACTED: base64 image]", value)
        s = _API_KEY_RE.sub("[REDACTED: credential]", s)
        if redact_pii and len(s) > 500:
            s = _truncate_text(s)
        return s
    if isinstance(value, dict):
        return {k: redact_value(v, redact_pii=redact_pii) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_value(v, redact_pii=redact_pii) for v in value]
    return value


def process_trace_inputs(inputs: dict, *, redact_pii: bool = False) -> dict:
    return redact_value(inputs, redact_pii=redact_pii)


def process_trace_outputs(outputs: Any, *, redact_pii: bool = False) -> Any:
    return redact_value(outputs, redact_pii=redact_pii)
