"""
Bravo AI model constants — locked Apr 28, 2026 by Andy.

Import from here; never hardcode model names inline.
"""

# Chat, routing, and context assembly — fast + capable
SONNET_MODEL = "claude-sonnet-4-6"

# Action execution, proposal generation, complex multi-step reasoning — more powerful
OPUS_MODEL = "claude-opus-4-7"

# Fast classifier / shortcut routing — low cost
HAIKU_MODEL = "claude-haiku-4-5"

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
REPORTING_FORCE_SQL_PIPELINE: bool = True


def select_model(user_message: str = "", workflow_id: str = "") -> str:
    """
    Heuristic: return OPUS_MODEL for complex action execution, SONNET_MODEL otherwise.

    Called by the engine before dispatching to an agent that will execute writes.
    Read/chat paths always use SONNET.
    """
    if workflow_id and workflow_id in _OPUS_WORKFLOW_IDS:
        return OPUS_MODEL
    if user_message:
        msg_lower = user_message.lower()
        if any(kw in msg_lower for kw in _OPUS_KEYWORDS):
            return OPUS_MODEL
    return SONNET_MODEL
