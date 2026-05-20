"""
Client portal chip generator.

Produces the 3-4 pre-loaded suggestion chips the CLIENT sees at the top of
the Bravo chat bar. Chips are dynamic — they change based on the caller's
persona and what they actually have in front of them right now.

Dynamic signal layer (user-specific, highest priority):
  - Project in REVIEW status that needs their approval/feedback  → priority 0
  - Overdue invoice                                              → priority 0
  - Tasks in REVISIONS_REQUIRED on their projects               → priority 0
  - Pending proposal awaiting their review                      → priority 0
  - Sent (non-overdue) invoice that needs payment               → priority 1
  - Project in REVISION (sent back for changes)                 → priority 1
  - Project newly submitted / pending LFB approval              → priority 2

Static persona-default layer (fallback when no dynamic signals fire):
  Persona is detected once per hour from: team size, active-project count,
  invoice cadence → large_structured | growing_brand | solo_operator | hands_off.

Design principles:
  - Chip prompts are natural-language user messages. Clicking sends them
    through the normal Bravo WebSocket — nothing here writes data.
  - Project/invoice names are embedded in prompts so the conversation is
    grounded in what the client is actually looking at.
  - All reads are scoped to this client — never cross-client data.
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


def _chip(id: str, label: str, prompt: str, *, icon: str = "", priority: int = 5) -> Dict[str, Any]:
    return {"id": id, "label": label, "prompt": prompt, "icon": icon, "priority": priority}


def _truncate(name: str, n: int = 30) -> str:
    return name if len(name) <= n else name[:n - 1] + "…"


# ---------------------------------------------------------------------------
# Per-persona chip sets (static fallback)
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
# Live-signal overrides — truly user-specific chips from real data
# ---------------------------------------------------------------------------


def _dynamic_chips_for(user) -> List[Dict[str, Any]]:
    """
    Return high-priority chips driven by what this client actually has open.

    Every chip is uniquely theirs — project names and invoice amounts appear
    directly in chip labels and prompts so the conversation is immediately
    grounded in their specific situation.
    """
    chips: List[Dict[str, Any]] = []

    # --- Project-based signals ----------------------------------------------
    try:
        from project.models import Project
        from project.constants import ProjectStatusChoices

        active_projects = Project.objects.filter(client=user).exclude(
            status__in=[
                ProjectStatusChoices.COMPLETED,
                ProjectStatusChoices.CANCELLED,
                ProjectStatusChoices.ARCHIVED,
            ]
        )

        # Project in REVIEW — client needs to approve/provide feedback (urgent)
        review_project = (
            active_projects.filter(status=ProjectStatusChoices.REVIEW)
            .order_by("-review_at")
            .first()
        )
        if review_project:
            name = _truncate(review_project.name)
            chips.append(
                _chip(
                    "project-in-review",
                    f"Review ready: {name}",
                    f"My project '{review_project.name}' is ready for review. Walk me through what I need to approve or give feedback on.",
                    icon="eye",
                    priority=0,
                )
            )

        # Project in REVISION — sent back for changes, may want an update
        revision_project = (
            active_projects.filter(status=ProjectStatusChoices.REVISION)
            .order_by("-revision_at")
            .first()
        )
        if revision_project:
            name = _truncate(revision_project.name)
            chips.append(
                _chip(
                    "project-in-revision",
                    f"Revision: {name}",
                    f"What's the current status of revisions on '{revision_project.name}'? Has anything been updated?",
                    icon="edit",
                    priority=1,
                )
            )

        # Project pending LFB approval — keep client informed it's being reviewed
        pending_project = (
            active_projects.filter(status=ProjectStatusChoices.PENDING)
            .order_by("-created_at")
            .first()
        )
        if pending_project:
            name = _truncate(pending_project.name)
            chips.append(
                _chip(
                    "pending-project",
                    f"Submitted: {name}",
                    f"What's the status of my submitted project '{pending_project.name}'? Has it been approved yet?",
                    icon="clock",
                    priority=2,
                )
            )

    except Exception as exc:
        logger.debug("client chips: project check failed for %s: %s", getattr(user, "id", "?"), exc)

    # --- Proposal signals ---------------------------------------------------
    try:
        from project.models import ProjectProposal

        latest_sent = (
            ProjectProposal.objects.filter(client=user)
            .filter(status__in=["sent", "re_sent", "ready"])
            .order_by("-updated_at")
            .first()
        )
        if latest_sent:
            name = _truncate(latest_sent.title or "your latest engagement")
            chips.append(
                _chip(
                    "review-proposal",
                    f"Proposal: {name}",
                    f"Show me the proposal for '{latest_sent.title or 'my latest engagement'}' — what do I need to review and decide?",
                    icon="file-text",
                    priority=0,
                )
            )
    except Exception as exc:
        logger.debug("client chips: proposal check failed for %s: %s", getattr(user, "id", "?"), exc)

    # --- Invoice signals ----------------------------------------------------
    try:
        from billing.models import Invoice
        from billing.constants import BillStatusChoices

        today = timezone.now().date()

        # Overdue invoice — highest urgency
        overdue_invoice = (
            Invoice.objects.filter(client=user)
            .exclude(status__in=[BillStatusChoices.PAID, BillStatusChoices.CANCELLED])
            .filter(due_date__lt=today)
            .order_by("due_date")
            .first()
        )
        if overdue_invoice:
            days_late = (today - overdue_invoice.due_date).days
            chips.append(
                _chip(
                    "overdue-invoice",
                    f"Invoice overdue ({days_late}d)",
                    f"I have an overdue invoice — what's the balance, what's it for, and how do I pay it?",
                    icon="alert",
                    priority=0,
                )
            )

        # Sent invoice not yet overdue — prompt to pay before it's late
        elif (
            sent_invoice := Invoice.objects.filter(
                client=user,
                status=BillStatusChoices.SENT,
                due_date__gte=today,
            )
            .order_by("due_date")
            .first()
        ):
            days_until_due = (sent_invoice.due_date - today).days
            label = (
                "Invoice due today"
                if days_until_due == 0
                else f"Invoice due in {days_until_due}d"
            )
            chips.append(
                _chip(
                    "sent-invoice",
                    label,
                    f"I have an invoice due {'today' if days_until_due == 0 else f'in {days_until_due} days'}. What's it for and how do I pay it?",
                    icon="credit-card",
                    priority=1,
                )
            )

    except Exception as exc:
        logger.debug("client chips: invoice check failed for %s: %s", getattr(user, "id", "?"), exc)

    return chips


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def get_chips(user, *, limit: int = 4) -> Dict[str, Any]:
    """Return the chip payload for a CLIENT user's portal header.

    Output shape:

        {
          "persona": "large_structured",
          "persona_reason": "3 active people, 5 active projects",
          "chips": [
            {"id": "...", "label": "...", "prompt": "...", "icon": "...", "priority": 1},
            ...
          ],
        }

    Non-CLIENT users get an empty chip list.
    """
    if user is None or getattr(user, "role", None) != UserRoleChoices.CLIENT:
        return {"persona": None, "persona_reason": "", "chips": []}

    persona_result = detect_persona(user)
    persona = persona_result.persona

    defaults = list(_PERSONA_DEFAULT_CHIPS.get(persona, []))
    dynamic = _dynamic_chips_for(user)

    # Dynamic first (priority=0 beats persona defaults), dedupe by id, sort, trim.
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
