"""
Bravo AI model constants — locked Apr 28, 2026 by Andy.

Import from here; never hardcode model names inline.

Provider selection is controlled by the LLM_PROVIDER Django setting
("anthropic" or "openai", default "openai"). Switch providers by setting:
    LLM_PROVIDER=anthropic  →  uses Anthropic Claude models below
    LLM_PROVIDER=openai     →  uses OpenAI GPT models below
"""

# ── Anthropic models ──────────────────────────────────────────────────────────
# Chat, routing, and context assembly — fast + capable
SONNET_MODEL = "claude-sonnet-4-6"

# Action execution, proposal generation, complex multi-step reasoning — more powerful
OPUS_MODEL = "claude-opus-4-7"

# Fast classifier / shortcut routing — low cost
HAIKU_MODEL = "claude-haiku-4-5"

# ── OpenAI equivalent models ──────────────────────────────────────────────────
# Standard chat, routing, and context assembly
OPENAI_MODEL = "gpt-4o"

# Fast classifier / shortcut routing — low cost
OPENAI_MODEL_FAST = "gpt-4o-mini"

# Most capable OpenAI model — used wherever Opus would be used on Anthropic
OPENAI_MODEL_OPUS = "gpt-4o"

# Heuristic: messages/workflows that warrant Opus over Sonnet
# An action is "complex" if it involves multi-entity write operations,
# proposal generation, or multi-step financial calculations.
_OPUS_KEYWORDS = frozenset(
    [
        "proposal",
        "generate proposal",
        "prepare proposal",
        "complex",
        "financial summary",
        "invoice breakdown",
        "contract",
        "negotiations",
        "multi-step",
        "reconcile",
    ]
)

_OPUS_WORKFLOW_IDS = frozenset(
    [
        "prepare_proposal",
        "check_proposal_readiness",
        "create_invoice",
    ]
)


# ── Reporting pipeline mode ───────────────────────────────────────────────────
# Set to True to bypass ORM tools and always run every reporting question
# through the full NL SQL generator pipeline. Use this to test SQL generation.
# Set back to False for normal production use (ORM tools are faster + cheaper).
REPORTING_FORCE_SQL_PIPELINE: bool = False


def select_model(user_message: str = "", workflow_id: str = "") -> str:
    """Return the best model name for the active LLM_PROVIDER.

    Uses Opus/gpt-4o for complex action execution, Sonnet/gpt-4o-mini otherwise.
    Called by the engine before dispatching to an agent that executes writes.
    Read/chat paths always use the standard model.
    """
    from django.conf import settings

    provider = getattr(settings, "LLM_PROVIDER", "openai").lower()

    use_powerful = (workflow_id and workflow_id in _OPUS_WORKFLOW_IDS) or (
        user_message and any(kw in user_message.lower() for kw in _OPUS_KEYWORDS)
    )

    if provider == "anthropic":
        return OPUS_MODEL if use_powerful else SONNET_MODEL
    return OPENAI_MODEL_OPUS if use_powerful else OPENAI_MODEL
