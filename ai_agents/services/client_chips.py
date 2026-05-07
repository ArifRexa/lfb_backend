"""
Client portal chip generator.

Produces the 3-4 pre-loaded suggestion chips the CLIENT sees at the top of
the Bravo chat bar. Chips are dynamic — they change based on the caller's
persona and what they actually have in front of them right now.

Design principles:

- Chips are **suggestions**, not commands. They appear as buttons the user
  can tap to pre-fill the chat input. Nothing here writes data.
- Every chip's `prompt` is a natural-language user message. When clicked,
  the portal UI sends it through the normal Bravo WebSocket.
- We NEVER surface cross-client or internal info in a chip label/prompt.
  All data reads are scoped via `ai_agents.tools._scope.is_client` + the
  queryset filters tools already use.
- Chip generation is cheap (a handful of queries). No Redis cache is
  required — clients hit this on portal load only.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any, Dict, List, Optional

from django.utils import timezone

from ai_agents.services.client_persona import (
    PERSONA_GROWING_BRAND,
    PERSONA_HANDS_OFF,
    PERSONA_LARGE_STRUCTURED,
    PERSONA_SOLO_OPERATOR,
    detect_persona,
)
from user.constants import UserRoleChoices

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Chip shape
# ---------------------------------------------------------------------------
#
#   {
#     "id": "status-all",              short stable key
#     "label": "What's in flight?",    button text the user sees
#     "prompt": "Show me status...",   message sent when clicked
#     "icon": "activity",              optional — frontend's icon library
#     "priority": 1,                   lower = more prominent
#   }
#
# The frontend picks the top 3-4 by priority and renders them.


def _chip(id: str, label: str, prompt: str, *, icon: str = "", priority: int = 5) -> Dict[str, Any]:
    return {
        "id": id,
        "label": label,
        "prompt": prompt,
        "icon": icon,
        "priority": priority,
    }


# ---------------------------------------------------------------------------
# Per-persona chip sets (starting point before live-signal overrides)
# ---------------------------------------------------------------------------

_PERSONA_DEFAULT_CHIPS: Dict[str, List[Dict[str, Any]]] = {
    PERSONA_LARGE_STRUCTURED: [
        _chip("needs-approval", "What needs my approval?", "What needs my approval right now?", icon="check-circle", priority=1),
        _chip("whats-blocked", "What's blocked?", "What's blocked across my projects — and who needs to act?", icon="alert", priority=2),
        _chip("status-pipeline", "Pipeline status", "Give me a status summary of everything in flight.", icon="activity", priority=3),
        _chip("unpaid-invoices", "Open invoices", "Show me any unpaid invoices.", icon="file-text", priority=4),
    ],
    PERSONA_GROWING_BRAND: [
        _chip("status-all", "What's in flight?", "What projects do I have in flight, and where are they?", icon="activity", priority=1),
        _chip("needs-me", "What needs me?", "Anything waiting on me this week?", icon="check-circle", priority=2),
        _chip("latest-proposal", "Latest proposal", "Show me my latest proposal and its status.", icon="file-text", priority=3),
        _chip("recent-invoices", "Invoices", "Show my recent invoices.", icon="credit-card", priority=4),
    ],
    PERSONA_SOLO_OPERATOR: [
        _chip("my-day", "Today's picture", "Show me my projects and invoices side-by-side.", icon="sun", priority=1),
        _chip("overdue", "Overdue items", "Anything overdue — projects or invoices?", icon="alert", priority=2),
        _chip("needs-me", "What needs me?", "What's waiting on me?", icon="check-circle", priority=3),
        _chip("new-project", "Start a project", "I'd like to start a new project.", icon="plus-circle", priority=4),
    ],
    PERSONA_HANDS_OFF: [
        _chip("status-light", "How's everything?", "Give me a quick reassuring update on all my projects.", icon="heart", priority=1),
        _chip("milestones", "Upcoming milestones", "What milestones are coming up this month?", icon="calendar", priority=2),
        _chip("recent-invoices", "Latest invoices", "Show my most recent invoices.", icon="credit-card", priority=3),
    ],
}


# ---------------------------------------------------------------------------
# Live-signal overrides — small set of high-value chips driven by real data
# ---------------------------------------------------------------------------


def _dynamic_chips_for(user) -> List[Dict[str, Any]]:
    """Return a few chips driven by actual data (overdue invoice, new proposal)."""
    chips: List[Dict[str, Any]] = []

    # --- New proposal awaiting their review -----------------------------
    try:
        from project.models import ProjectProposal

        latest_sent = (
            ProjectProposal.objects.filter(client=user)
            .filter(status__in=["sent", "re_sent", "ready"])
            .order_by("-updated_at")
            .first()
        )
        if latest_sent:
            chips.append(
                _chip(
                    "review-proposal",
                    "Review proposal",
                    f"Show me the proposal for {latest_sent.title or 'the latest engagement'} and what I need to decide.",
                    icon="file-text",
                    priority=0,  # beats persona defaults
                )
            )
    except Exception as exc:
        logger.debug("chips: proposal check failed for %s: %s", getattr(user, "id", "?"), exc)

    # --- Overdue invoice ------------------------------------------------
    try:
        from billing.models import Invoice
        from billing.constants import BillStatusChoices

        today = timezone.now().date()
        has_overdue = (
            Invoice.objects.filter(client=user)
            .exclude(status__in=[BillStatusChoices.PAID, BillStatusChoices.CANCELLED])
            .filter(due_date__lt=today)
            .exists()
        )
        if has_overdue:
            chips.append(
                _chip(
                    "overdue-invoice",
                    "Overdue invoice",
                    "I see an overdue invoice — what's the balance and what's it for?",
                    icon="alert",
                    priority=0,
                )
            )
    except Exception as exc:
        logger.debug("chips: invoice check failed for %s: %s", getattr(user, "id", "?"), exc)

    return chips


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def get_chips(user, *, limit: int = 4) -> Dict[str, Any]:
    """Return the chip payload for a CLIENT user's portal header.

    Output shape (consumed by the frontend chip bar):

        {
          "persona": "large_structured",
          "persona_reason": "3 active people, 5 active projects",
          "chips": [
            {"id": "...", "label": "...", "prompt": "...", "icon": "...", "priority": 1},
            ...
          ],
        }

    Non-CLIENT users get an empty chip list. The caller (the REST view) is
    expected to role-gate before calling this — but we defend in depth.
    """
    if user is None or getattr(user, "role", None) != UserRoleChoices.CLIENT:
        return {"persona": None, "persona_reason": "", "chips": []}

    persona_result = detect_persona(user)
    persona = persona_result.persona

    defaults = list(_PERSONA_DEFAULT_CHIPS.get(persona, []))
    dynamic = _dynamic_chips_for(user)

    # Merge (dynamic first because they have priority=0), dedupe by id,
    # sort by priority, then trim.
    seen: set[str] = set()
    merged: List[Dict[str, Any]] = []
    for chip in dynamic + defaults:
        if chip["id"] in seen:
            continue
        seen.add(chip["id"])
        merged.append(chip)

    merged.sort(key=lambda c: c.get("priority", 99))

    return {
        "persona": persona,
        "persona_reason": persona_result.reason,
        "chips": merged[: max(1, int(limit))],
    }
