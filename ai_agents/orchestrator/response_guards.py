"""
Response guards — last line of defense before emitting assistant text.

Two guards run in `_finalize_response` before a draft is sent to the user:

- **Circuit-breaker (D.4):** if the agent emits the same fallback message twice
  in a row within a session, the second emission is replaced with a specific
  gap-analysis template so the user doesn't see the identical dismissal twice.

- **Tool-inventory guard (D.5):** if a draft claims "I don't have access to X"
  AND a tool exists whose name or description matches X, log a warning and
  replace the misleading claim with a corrected message. A full LLM retry is
  deferred — this guard at least prevents the user from seeing false refusals.
"""
import hashlib
import logging
import re
from typing import Optional, Sequence

from langchain_core.tools import BaseTool

logger = logging.getLogger(__name__)


# Substrings that identify a "fallback / dismissal" response. Kept in sync with
# WRONG_DOMAIN_PHRASES in delegation_mixin.py; widen carefully — false positives
# here turn legitimate clarifications into circuit-breaker replacements.
FALLBACK_PHRASES: tuple[str, ...] = (
    "not sure which specialist",
    "could you rephrase",
    "could you clarify",
    "i don't have access to",
    "i do not have access to",
    "i can't help with",
    "i cannot help with",
    "unable to assist",
    "not within my domain",
    "outside my scope",
    "i'm not able to",
    "i am not able to",
    "beyond my capabilities",
    "i can't provide",
    "i cannot provide",
    "not sure how to respond",
    "not equipped to",
)

# Phrases that indicate the agent is claiming NO access to something — more
# specific than generic fallbacks, because tool-inventory guard only applies
# when the claim is about lacking a capability.
NO_ACCESS_PHRASES: tuple[str, ...] = (
    "i don't have access to",
    "i do not have access to",
    "no access to",
    "can't access",
    "cannot access",
    "don't have the tools",
    "don't have tools for",
)


# ---------- normalization + detection ----------


_PUNCT = re.compile(r"[^a-z0-9 ]+")
_WS = re.compile(r"\s+")


def _normalize(text: str) -> str:
    text = text.lower()
    text = _PUNCT.sub(" ", text)
    return _WS.sub(" ", text).strip()


def is_fallback_response(content: str) -> bool:
    if not content:
        return True  # empty is a fallback
    low = content.lower()
    return any(p in low for p in FALLBACK_PHRASES)


def fallback_hash(content: str) -> str:
    return hashlib.sha1(_normalize(content).encode("utf-8")).hexdigest()[:16]


# ---------- D.4: circuit-breaker ----------


def _gap_analysis_template(context_summary: Optional[str] = None) -> str:
    known = context_summary or "the message you just sent"
    return (
        f"Let me be specific. I have: {known}. "
        "What I'm missing is the detail I need to act — can you give me "
        "either (a) a concrete next step you want me to take, or "
        "(b) the specific thing you're trying to find out?"
    )


def circuit_breaker_replacement(
    last_hash: Optional[str],
    current_content: str,
    context_summary: Optional[str] = None,
) -> Optional[str]:
    """
    If the same fallback message is about to fire twice in a row, return a
    replacement string. Otherwise return None (caller emits the original).
    """
    if not is_fallback_response(current_content):
        return None
    current_hash = fallback_hash(current_content)
    if last_hash and last_hash == current_hash:
        logger.warning(
            "Circuit-breaker tripped: identical fallback hash %s — replacing",
            current_hash,
        )
        return _gap_analysis_template(context_summary)
    return None


# ---------- D.5: tool-inventory guard ----------


# Tokens we extract from the draft's no-access claim — try to find a tool
# whose name/description matches any of these tokens.
_STOPWORDS = {
    "the", "a", "an", "to", "for", "of", "and", "or", "any", "some",
    "i", "you", "it", "that", "this", "those", "them", "have", "not", "dont",
    "access", "tool", "tools", "information", "data", "about",
}


def _extract_topic_tokens(content: str) -> list[str]:
    """Pull likely-topic words from a no-access claim. Naive — good enough."""
    low = content.lower()
    # Take the sentence containing the no-access phrase.
    sentence = low
    for p in NO_ACCESS_PHRASES:
        if p in low:
            idx = low.index(p)
            # 200 chars on either side.
            sentence = low[max(0, idx - 50) : idx + len(p) + 200]
            break
    tokens = _PUNCT.sub(" ", sentence).split()
    return [t for t in tokens if len(t) >= 3 and t not in _STOPWORDS]


def find_matching_tool(
    content: str, tools: Sequence[BaseTool]
) -> Optional[BaseTool]:
    """
    If `content` claims no-access AND a bound tool matches, return that tool.

    Match is lexical: any topic token appears in the tool's name or description.
    Deliberately greedy — a false positive only gives a helpful nudge, while a
    false negative lets a misleading refusal ship.
    """
    low = content.lower()
    if not any(p in low for p in NO_ACCESS_PHRASES):
        return None
    tokens = _extract_topic_tokens(content)
    if not tokens:
        return None

    for tool in tools:
        tool_text = f"{tool.name} {tool.description or ''}".lower()
        for tok in tokens:
            if tok in tool_text:
                return tool
    return None


def tool_guard_replacement(tool: BaseTool) -> str:
    """Replacement text when the tool-inventory guard fires."""
    return (
        f"Actually I do have a tool for that (`{tool.name}`) — let me try it. "
        "If it doesn't answer your question, I'll say so specifically."
    )
