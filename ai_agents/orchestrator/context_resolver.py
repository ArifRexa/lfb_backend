"""
ContextResolver — resolves ambiguous references before agent processing.

Resolves entity references in user messages:
- Project codes: "ACM001", "PRJ-001" → project ID
- PO codes: "PO-00001" → purchase order ID
- Invoice codes: "INV-00001" → invoice ID
- Opportunity codes: "OPP-00001" → opportunity ID
- "that project" / "this client" → from focus context
- User names: "Andrew" → user ID (approximate match)

The resolver enriches the agent state's focus context without using LLM calls.
It runs before supervisor routing for every message.
"""

import logging
import re
from typing import Any

logger = logging.getLogger(__name__)

# Patterns for entity code detection
_CODE_PATTERNS = [
    # Project codes: letter prefix + digits (e.g., ACM001, TST002)
    (re.compile(r"\b([A-Z]{2,5})(\d{3,6})\b"), "project"),
    # PO codes: PO-XXXXX
    (re.compile(r"\bPO-?(\d{3,6})\b", re.I), "purchase_order"),
    # Invoice codes: INV-XXXXX
    (re.compile(r"\bINV-?(\d{3,6})\b", re.I), "invoice"),
    # Opportunity codes: OPP-XXXXX
    (re.compile(r"\bOPP-?(\d{3,6})\b", re.I), "opportunity"),
]

# Pronouns that resolve from focus context
_FOCUS_PRONOUNS = {
    "project": ["that project", "this project", "the project", "current project"],
    "client": ["that client", "this client", "the client", "current client"],
    "task": ["that task", "this task", "the task"],
}


def resolve_context(user_message: str, state: dict) -> dict:
    """
    Resolve entity references in a user message and enrich the state's focus context.

    This is a deterministic operation — no LLM calls.
    Returns the updated state with enriched focus context.
    """
    focus = state.get("agent_context", {}).get("focus", {})
    resolved = {}

    message_lower = user_message.lower()

    # 1. Resolve pronoun references from existing focus
    for entity_type, phrases in _FOCUS_PRONOUNS.items():
        if any(phrase in message_lower for phrase in phrases):
            focus_key = f"{entity_type}_id"
            if focus_key in focus:
                resolved[focus_key] = focus[focus_key]
                logger.debug("Resolved '%s' from focus: %s=%s", entity_type, focus_key, focus[focus_key])

    # 2. Resolve entity codes from the message
    for pattern, entity_type in _CODE_PATTERNS:
        match = pattern.search(user_message)
        if match:
            code = match.group(0)
            entity_id = _lookup_entity_by_code(code, entity_type)
            if entity_id:
                resolved[f"{entity_type}_id"] = entity_id
                resolved[f"{entity_type}_code"] = code
                logger.debug("Resolved %s code '%s' → ID %s", entity_type, code, entity_id)

    # 3. Update focus context with resolved entities
    if resolved:
        agent_context = dict(state.get("agent_context", {}))
        current_focus = dict(agent_context.get("focus", {}))
        current_focus.update(resolved)
        agent_context["focus"] = current_focus
        state = {**state, "agent_context": agent_context}

    return state


def _lookup_entity_by_code(code: str, entity_type: str) -> int | None:
    """
    Look up an entity ID by its code. Returns None if not found.

    Uses direct DB queries — no LLM.
    """
    try:
        if entity_type == "project":
            from project.models import Project
            project = Project.objects.filter(code__iexact=code).only("id").first()
            return project.id if project else None

        elif entity_type == "purchase_order":
            from purchase_order.models import Order
            # Strip PO- prefix for lookup
            clean_code = re.sub(r"^PO-?", "", code, flags=re.I)
            order = Order.objects.filter(code__icontains=clean_code).only("id").first()
            return order.id if order else None

        elif entity_type == "invoice":
            from billing.models import Invoice
            inv = Invoice.objects.filter(code__iexact=code).only("id").first()
            if not inv:
                clean_code = re.sub(r"^INV-?", "", code, flags=re.I)
                inv = Invoice.objects.filter(code__icontains=clean_code).only("id").first()
            return inv.id if inv else None

        elif entity_type == "opportunity":
            from project.models import Opportunity
            opp = Opportunity.objects.filter(code__icontains=code).only("id").first()
            return opp.id if opp else None

    except Exception as e:
        logger.warning("Entity lookup failed for %s '%s': %s", entity_type, code, e)

    return None
