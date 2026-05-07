"""
Proposal lifecycle state machine.

Centralises every ProjectProposal.status transition — validates the move is
legal, stamps the `<new_status>_at` field, emits a BravoAuditEvent, and fires
side-effects (notably the Proposal → Project handoff on WON).

All status changes for new code must go through `advance()`. The model's
legacy `on_approved` hook on save() remains for backward compat with the
pre-2026-04-20 APPROVED/PENDING/REJECTED/REVIEW flow.
"""

from __future__ import annotations

from typing import Optional

from django.db import transaction
from django.utils import timezone

from project.constants import ProjectProposalStatusChoices as S


class IllegalTransitionError(ValueError):
    """Raised when the requested status change is not in the transition graph."""


_TRANSITIONS: dict[str, list[str]] = {
    S.DRAFT: [S.IN_PROGRESS, S.READY, S.ARCHIVED],
    S.IN_PROGRESS: [S.DRAFT, S.READY, S.ARCHIVED],
    S.READY: [S.IN_PROGRESS, S.SENT, S.ARCHIVED],
    S.SENT: [S.WON, S.LOST, S.REVISION_REQUESTED, S.ARCHIVED],
    S.REVISION_REQUESTED: [S.REVISED, S.LOST, S.ARCHIVED],
    S.REVISED: [S.IN_PROGRESS, S.RE_SENT, S.ARCHIVED],
    S.RE_SENT: [S.WON, S.LOST, S.REVISION_REQUESTED, S.ARCHIVED],
    S.WON: [S.ARCHIVED],
    S.LOST: [S.DRAFT, S.ARCHIVED],
    S.ARCHIVED: [S.DRAFT],
    # Legacy states retained for backward compat with existing rows.
    S.PENDING: [S.SENT, S.WON, S.LOST, S.REVISION_REQUESTED, S.ARCHIVED],
    S.APPROVED: [S.WON, S.ARCHIVED],
    S.REJECTED: [S.LOST, S.ARCHIVED, S.DRAFT],
    S.REVIEW: [S.REVISION_REQUESTED, S.SENT, S.ARCHIVED],
}


_TIMESTAMP_FIELDS: dict[str, str] = {
    S.DRAFT: "draft_at",
    S.IN_PROGRESS: "in_progress_at",
    S.READY: "ready_at",
    S.SENT: "sent_at",
    S.REVISION_REQUESTED: "revision_requested_at",
    S.REVISED: "revised_at",
    S.RE_SENT: "re_sent_at",
    S.WON: "won_at",
    S.LOST: "lost_at",
    S.ARCHIVED: "archived_at",
    S.PENDING: "pending_at",
    S.APPROVED: "approved_at",
    S.REJECTED: "rejected_at",
    S.REVIEW: "review_at",
}


TERMINAL = {S.WON, S.LOST, S.ARCHIVED}


def allowed_next(current: str) -> list[str]:
    return list(_TRANSITIONS.get(current, []))


def can_transition(current: str, target: str) -> bool:
    return target in _TRANSITIONS.get(current, [])


@transaction.atomic
def advance(
    proposal,
    new_status: str,
    user=None,
    session=None,
    reason: str = "",
):
    """
    Move `proposal` into `new_status`. Validates the transition, stamps the
    appropriate `<status>_at` field, saves, emits audit, runs side-effects.

    Returns the saved proposal. Raises IllegalTransitionError if the move
    isn't in the transition graph.
    """
    old_status = proposal.status
    if old_status == new_status:
        return proposal

    if not can_transition(old_status, new_status):
        raise IllegalTransitionError(
            f"Proposal {proposal.pk}: cannot transition from "
            f"'{old_status}' to '{new_status}'. "
            f"Allowed: {allowed_next(old_status)}"
        )

    proposal.status = new_status
    ts_field = _TIMESTAMP_FIELDS.get(new_status)
    if ts_field and not getattr(proposal, ts_field, None):
        setattr(proposal, ts_field, timezone.now())
    proposal.save()

    _emit_audit(proposal, old_status, new_status, user, session, reason)

    if new_status == S.WON:
        _on_won(proposal, user=user, session=session)

    return proposal


def _emit_audit(proposal, old: str, new: str, user, session, reason: str) -> None:
    if session is None:
        return
    try:
        from ai_agents.models import BravoAuditEvent

        BravoAuditEvent.objects.create(
            session=session,
            event_type="proposal_status_changed",
            workflow_type="proposal_lifecycle",
            resolved_entities={"proposal_id": proposal.pk},
            action_executed={
                "from": old,
                "to": new,
                "reason": reason,
                "user_id": getattr(user, "id", None),
            },
            outputs={"proposal_id": proposal.pk, "status": new},
        )
    except Exception:
        # Audit must never break the state machine.
        pass


def _on_won(proposal, user=None, session=None) -> None:
    """
    Proposal accepted by the client — create the Project + CO + tasks.

    Implemented in `project/services/proposal_to_project.py` (E1.6). If that
    module isn't available yet, the transition still succeeds; handoff can
    be re-run later via the same service.
    """
    try:
        from project.services.proposal_to_project import (
            handoff_proposal_to_project,
        )
    except ImportError:
        return
    handoff_proposal_to_project(proposal, user=user, session=session)
