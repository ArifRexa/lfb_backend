"""Provider-agnostic helpers for reading LLM message content.

OpenAI returns ``AIMessage.content`` as a plain string. Anthropic returns it
as a list of content blocks (``[{"type": "text", "text": "..."}, {"type":
"tool_use", ...}]``). Any code that does ``in``/regex/``.strip()`` on
``.content`` directly will crash or silently stringify the whole list under
Anthropic — wrap the access with :func:`coerce_to_text` instead.
"""

from typing import Any


def coerce_to_text(content: Any) -> str:
    """Normalize LLM content to a plain string.

    Anthropic returns multi-part content as a list of blocks like
    ``[{"type": "text", "text": "..."}, {"type": "tool_use", ...}]`` while
    OpenAI usually returns a plain string. Callers that want to regex the
    body need a single string regardless of provider.

    Returns the concatenated text of all text blocks, or "" if nothing
    textual is present. Never raises.
    """
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                # Anthropic: {"type": "text", "text": "..."}
                text = block.get("text")
                if isinstance(text, str):
                    parts.append(text)
            else:
                # Unknown block type (tool_use, image, etc.) — skip
                continue
        return "".join(parts)
    try:
        return str(content)
    except Exception:
        return ""


__all__ = ["coerce_to_text"]
