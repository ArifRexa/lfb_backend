"""
HB (Herschend) Contact Hierarchy Router — D6.

Determines which LFB contact should handle or be CC'd on a message/request
based on the 6-tier HB approval hierarchy.

Day-1 implementation: hardcoded dict with real names and roles.
Future: read from ClientProfile.approver_config JSONField when that field
is added to the client model.

Hierarchy tiers (1 = highest authority):
  1. Todd       — final approval authority
  2. Nicky      — primary day-to-day contact, 5-second UX standard
  3. BMo        — brand/merchandise decisions
  4. CMO        — marketing approvals
  5. Kyle       — operations / purchase approvals
  6. Store GMs  — individual park/location contacts
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Data types
# ---------------------------------------------------------------------------


@dataclass
class HBContact:
    name: str
    role: str
    tier: int
    email: str = ""
    slack_user_id: str = ""
    can_approve: list[str] = field(default_factory=list)


@dataclass
class RoutingDecision:
    primary: HBContact
    cc: list[HBContact]
    reason: str
    escalate_to: HBContact | None = None


# ---------------------------------------------------------------------------
# Day-1 hardcoded hierarchy
# (replace with DB/config lookup once ClientProfile.approver_config exists)
# ---------------------------------------------------------------------------

_HB_CONTACTS: dict[str, HBContact] = {
    "todd": HBContact(
        name="Todd",
        role="Executive Sponsor",
        tier=1,
        can_approve=["*"],  # full authority
    ),
    "nicky": HBContact(
        name="Nicky",
        role="Primary Contact / Brand Lead",
        tier=2,
        can_approve=["brand", "design", "copy", "proposal", "order", "shipment"],
    ),
    "bmo": HBContact(
        name="BMo",
        role="Brand & Merchandise Manager",
        tier=3,
        can_approve=["brand", "merchandise", "design"],
    ),
    "cmo": HBContact(
        name="CMO",
        role="Chief Marketing Officer",
        tier=4,
        can_approve=["marketing", "campaign", "digital"],
    ),
    "kyle": HBContact(
        name="Kyle",
        role="Operations & Procurement",
        tier=5,
        can_approve=["purchase_order", "shipment", "vendor"],
    ),
}

# Store GMs are added as needed — represented as a group here
_HB_STORE_GMS: list[HBContact] = [
    HBContact(name="Store GM (General)", role="Store General Manager", tier=6),
]

# ---------------------------------------------------------------------------
# Approval type → required tier
# ---------------------------------------------------------------------------

_APPROVAL_TIER_MAP: dict[str, int] = {
    "brand": 2,          # Nicky minimum
    "design": 2,
    "copy": 2,
    "proposal": 2,
    "order": 2,
    "shipment": 2,
    "merchandise": 3,    # BMo minimum
    "marketing": 4,      # CMO minimum
    "campaign": 4,
    "digital": 4,
    "purchase_order": 5, # Kyle minimum
    "vendor": 5,
    "executive": 1,      # Todd only
}

# ---------------------------------------------------------------------------
# Public interface
# ---------------------------------------------------------------------------


class HierarchyRouter:
    """
    Determine the right HB contact(s) to route a Bravo action to.

    Usage:
        router = HierarchyRouter()
        decision = router.route(approval_type="order", urgency="high")
        print(decision.primary.name)  # "Nicky"
        router.format_for_slack(decision)  # Slack-ready string
    """

    def __init__(self, client_config: dict | None = None):
        # client_config: future ClientProfile.approver_config JSONField
        # e.g. {"nicky": {"slack_user_id": "U12345", "email": "nicky@hb.com"}}
        self._contacts = dict(_HB_CONTACTS)
        if client_config:
            self._apply_client_overrides(client_config)

    def _apply_client_overrides(self, config: dict) -> None:
        for key, overrides in config.items():
            if key in self._contacts:
                contact = self._contacts[key]
                for attr, val in overrides.items():
                    if hasattr(contact, attr):
                        setattr(contact, attr, val)

    def route(
        self,
        approval_type: str,
        urgency: str = "normal",
        escalate: bool = False,
    ) -> RoutingDecision:
        """
        Return the primary contact and CC list for an approval type.

        Args:
            approval_type: One of the keys in _APPROVAL_TIER_MAP, or "general"
            urgency: "high" forces escalation to next tier up
            escalate: Explicit escalation request

        Returns:
            RoutingDecision with primary and cc contacts
        """
        approval_type = approval_type.lower()
        required_tier = _APPROVAL_TIER_MAP.get(approval_type, 2)  # default: Nicky

        if urgency == "high" or escalate:
            required_tier = max(1, required_tier - 1)

        # Find lowest-tier (highest-authority) contact that can approve
        eligible = [
            c for c in self._contacts.values()
            if c.tier <= required_tier and (
                "*" in c.can_approve or approval_type in c.can_approve
            )
        ]
        eligible.sort(key=lambda c: c.tier, reverse=True)  # most specific first

        if not eligible:
            primary = self._contacts["nicky"]
            reason = f"Defaulting to Nicky — no specific handler for '{approval_type}'"
        else:
            primary = eligible[0]
            reason = f"Tier {primary.tier} ({primary.role}) handles '{approval_type}' approvals"

        # CC: anyone higher up the chain who should be aware
        cc = [c for c in self._contacts.values() if c.tier < primary.tier]
        cc.sort(key=lambda c: c.tier)

        # Escalation target: next tier up
        escalate_to = next(
            (c for c in self._contacts.values() if c.tier == primary.tier - 1),
            None,
        )

        return RoutingDecision(
            primary=primary,
            cc=cc,
            reason=reason,
            escalate_to=escalate_to,
        )

    def route_for_slack_approval(
        self, approval_type: str, message_preview: str, urgency: str = "normal"
    ) -> dict:
        """
        Return a Slack Block Kit payload for an HB approval request.

        Formatted for Nicky's 5-second UX: single approve/reject action,
        clear context at the top.
        """
        decision = self.route(approval_type=approval_type, urgency=urgency)
        primary = decision.primary

        blocks = [
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": (
                        f"*Bravo Approval Request* — {approval_type.replace('_', ' ').title()}\n"
                        f"Routing to: *{primary.name}* ({primary.role})"
                    ),
                },
            },
            {"type": "divider"},
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": message_preview[:2900]},
            },
            {
                "type": "actions",
                "elements": [
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": "Approve"},
                        "style": "primary",
                        "action_id": f"hb_approve_{approval_type}",
                    },
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": "Reject"},
                        "style": "danger",
                        "action_id": f"hb_reject_{approval_type}",
                    },
                ],
            },
        ]

        return {
            "primary_contact": primary.name,
            "slack_user_id": primary.slack_user_id,
            "blocks": blocks,
            "decision": decision,
        }

    def format_for_prompt(self, approval_type: str) -> str:
        """Return a compact string for agent system prompts."""
        decision = self.route(approval_type)
        lines = [
            f"**HB Routing for '{approval_type}':**",
            f"  Primary: {decision.primary.name} ({decision.primary.role}, Tier {decision.primary.tier})",
            f"  Reason: {decision.reason}",
        ]
        if decision.cc:
            lines.append(f"  CC: {', '.join(c.name for c in decision.cc)}")
        if decision.escalate_to:
            lines.append(
                f"  Escalate to: {decision.escalate_to.name} if no response in 24h"
            )
        return "\n".join(lines)


# Singleton for import-time use in agents
_default_router: HierarchyRouter | None = None


def get_hb_router(client_config: dict | None = None) -> HierarchyRouter:
    """Return a HierarchyRouter instance, optionally with client-specific overrides."""
    global _default_router
    if client_config:
        return HierarchyRouter(client_config=client_config)
    if _default_router is None:
        _default_router = HierarchyRouter()
    return _default_router
