"""
Client Team tools (Phase 2 — client portal).

Tools that act on the caller's own ClientProfile + teammates:

- `FlagForTeammateTool`   — client-safe write. Routes a question to the
  teammate who actually owns the capability the asker lacks. Surfaces to
  the target on their next login.
- `ListTeammatesTool`     — client-safe read. Returns the other users on
  the same tenant, with their role + capability summary.
- `GetMyPermissionsTool`  — client-safe read. Returns the caller's own
  capabilities so Bravo can be honest about what it can help with.

All three are scoped to the caller's tenant. A CLIENT user can never
see or write to another tenant's team.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Type

from asgiref.sync import sync_to_async
from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from ai_agents.services.client_permissions import (
    membership_for,
    tenant_profile_for,
    user_capabilities,
)
from ai_agents.tools._scope import get_acting_user, is_client

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# FlagForTeammateTool — client-safe write
# ---------------------------------------------------------------------------


class FlagForTeammateInput(BaseModel):
    teammate_id: int = Field(description="User.id of the teammate to route to")
    question: str = Field(description="What the caller wants to ask / is asking about")
    capability: str = Field(
        default="",
        description=(
            "The capability the caller lacked (e.g. 'financials', 'orders'). "
            "Used for downstream analytics; may be left blank."
        ),
    )


class FlagForTeammateTool(BaseTool):
    name: str = "flag_for_teammate"
    description: str = (
        "Route a question from the current client user to a teammate on the "
        "same tenant who has the needed capability. Use when the caller "
        "asked for something above their permission and you want to hand it "
        "off — e.g. a Coordinator asking about billing, routed to the Owner. "
        "Creates a ClientFlaggedQuestion visible to the teammate next time "
        "they log in."
    )
    args_schema: Type[BaseModel] = FlagForTeammateInput

    def _run(self, teammate_id: int, question: str, capability: str = "") -> Dict[str, Any]:
        # Only CLIENT users call this — it's a client-portal helper.
        caller = get_acting_user()
        if caller is None:
            return {"error": "No acting user in context.", "success": False}

        profile = tenant_profile_for(caller)
        if profile is None:
            return {
                "error": "Couldn't determine your client tenant.",
                "success": False,
            }

        # Lazy imports to avoid circular model graph issues at module load.
        from client.models import ClientFlaggedQuestion, ClientMembership
        from user.models import User

        target_membership = (
            ClientMembership.objects.filter(
                user_id=teammate_id,
                client=profile,
                is_active=True,
            )
            .select_related("user")
            .first()
        )
        if target_membership is None:
            return {
                "error": (
                    "That teammate isn't on your account — I can only flag "
                    "questions for someone on your own team."
                ),
                "success": False,
            }

        target = target_membership.user

        if not (question or "").strip():
            return {
                "error": "Question text can't be empty.",
                "success": False,
            }

        flagged = ClientFlaggedQuestion.objects.create(
            client=profile,
            asked_by=caller,
            target=target,
            question=question.strip(),
            capability=(capability or "").strip()[:32],
        )

        logger.info(
            "[flag_for_teammate] client=%s asked_by=%s target=%s cap=%s",
            profile.id,
            caller.id,
            target.id,
            capability or "-",
        )

        return {
            "success": True,
            "flag_id": flagged.id,
            "target_name": target.name,
            "message": f"Flagged for {target.name}. They'll see it next time they log in.",
        }

    async def _arun(self, teammate_id: int, question: str, capability: str = "") -> Dict[str, Any]:
        return await sync_to_async(self._run)(teammate_id, question, capability)


# ---------------------------------------------------------------------------
# ListTeammatesTool — client-safe read
# ---------------------------------------------------------------------------


class ListTeammatesInput(BaseModel):
    capability_filter: str = Field(
        default="",
        description=(
            "If non-empty, return only teammates with this capability "
            "(e.g. 'financials' to find billing owner)."
        ),
    )


class ListTeammatesTool(BaseTool):
    name: str = "list_teammates"
    description: str = (
        "List the other users on the current client's account. Shows each "
        "person's role (owner/manager/coordinator/viewer) and whether they "
        "can handle financials, approvals, orders, etc. Use this to decide "
        "who to flag a question for when the caller asks about something "
        "above their own permission."
    )
    args_schema: Type[BaseModel] = ListTeammatesInput

    def _run(self, capability_filter: str = "") -> Dict[str, Any]:
        caller = get_acting_user()
        if caller is None:
            return {"error": "No acting user in context.", "success": False}

        profile = tenant_profile_for(caller)
        if profile is None:
            return {"success": True, "teammates": [], "note": "No tenant found."}

        from client.models import ClientMembership

        memberships = (
            ClientMembership.objects.filter(client=profile, is_active=True)
            .select_related("user")
            .order_by("role", "created_at")
        )

        caller_id = getattr(caller, "id", None)
        out: List[Dict[str, Any]] = []
        for m in memberships:
            if getattr(m.user, "id", None) == caller_id:
                continue
            caps = m.effective_permissions()
            if capability_filter and not caps.get(capability_filter, False):
                continue
            out.append(
                {
                    "user_id": m.user.id,
                    "name": m.user.name,
                    "role": m.role,
                    "capabilities": caps,
                }
            )

        return {"success": True, "teammates": out}

    async def _arun(self, capability_filter: str = "") -> Dict[str, Any]:
        return await sync_to_async(self._run)(capability_filter)


# ---------------------------------------------------------------------------
# InviteTeammateTool — client-safe write, HITL-approved
# ---------------------------------------------------------------------------
#
# Creates a new CLIENT User + ClientMembership on the caller's tenant, with
# permissions derived from the scenario answers Bravo collected during the
# onboarding conversation. The role (owner/manager/coordinator/viewer) is
# DERIVED from the flags — callers don't need to name the role.
#
# Role derivation (spec §2.3):
#   financials=T, approvals=T, orders=T, invite=T      → manager
#   financials=T, approvals=T, orders=T, invite=F      → manager (custom)
#   financials=F, approvals=designs-only, orders=F     → coordinator
#   everything False                                    → viewer


class InviteTeammateInput(BaseModel):
    name: str = Field(description="Full name of the teammate")
    email: str = Field(description="Teammate's email address")
    financials: bool = Field(
        default=False,
        description="Can this teammate see invoices, amounts, and payment status?",
    )
    approvals: bool = Field(
        default=False,
        description="Can this teammate approve expenditures and orders?",
    )
    approve_designs: bool = Field(
        default=False,
        description="Can this teammate approve design mockups on the owner's behalf?",
    )
    orders: bool = Field(
        default=False,
        description="Can this teammate place new orders or reorders?",
    )
    invite: bool = Field(
        default=False,
        description="Can this teammate invite other people to the portal?",
    )


def _derive_role(*, financials: bool, approvals: bool, orders: bool, invite: bool, approve_designs: bool) -> str:
    """Pick the best-fit role label for a set of permission answers."""
    # Manager — broad trust, can invite others
    if financials and approvals and orders:
        return "manager"
    # Coordinator — design-only approval, no $ or invites
    if approve_designs and not financials and not orders:
        return "coordinator"
    # Any mix with some trust but not full manager → coordinator
    if approve_designs or approvals or orders:
        return "coordinator"
    # Pure read — viewer
    return "viewer"


class InviteTeammateTool(BaseTool):
    name: str = "invite_teammate"
    description: str = (
        "Invite a new teammate onto the current client's account. Creates "
        "a CLIENT User (if not already) + a ClientMembership with the given "
        "capabilities. Role (owner/manager/coordinator/viewer) is derived "
        "automatically from the flags. The caller must have the `invite` "
        "capability; otherwise the call is blocked."
    )
    args_schema: Type[BaseModel] = InviteTeammateInput

    def _run(
        self,
        name: str,
        email: str,
        financials: bool = False,
        approvals: bool = False,
        approve_designs: bool = False,
        orders: bool = False,
        invite: bool = False,
    ) -> Dict[str, Any]:
        caller = get_acting_user()
        if caller is None:
            return {"error": "No acting user in context.", "success": False}

        # Only the Owner / Manager (capability=invite) can add teammates.
        from ai_agents.tools._scope import require_capability

        denied = require_capability("invite")
        if denied:
            return {
                "error": denied["error"],
                "redirect": denied.get("redirect"),
                "success": False,
            }

        profile = tenant_profile_for(caller)
        if profile is None:
            return {"error": "Couldn't determine your client tenant.", "success": False}

        from user.constants import UserRoleChoices
        from user.models import User
        from client.models import (
            ClientMembership,
            ClientTeamRoleChoices,
            default_permissions_for,
        )

        email = (email or "").strip().lower()
        name = (name or "").strip()
        if not email or "@" not in email:
            return {"error": "Valid email required.", "success": False}
        if not name:
            return {"error": "Teammate name required.", "success": False}

        # Idempotent user creation — if the email already belongs to a CLIENT
        # user on this tenant, re-use them. Never silently mutate someone on
        # a different tenant.
        user = User.objects.filter(email__iexact=email).first()
        if user is not None and getattr(user, "role", None) != UserRoleChoices.CLIENT:
            return {
                "error": f"{email} is already on the LFB team — can't invite a staff member as a client.",
                "success": False,
            }
        if user is not None:
            existing_elsewhere = ClientMembership.objects.filter(user=user).exclude(client=profile).exists()
            if existing_elsewhere:
                return {
                    "error": f"{email} is already on another client's account. Ask them to sign in with a different email.",
                    "success": False,
                }

        if user is None:
            # Create the shell User account. The invite email (sent
            # separately) carries a password-reset link — we don't want
            # to invent a password here, but User.save calls full_clean
            # which rejects blank. Use set_unusable_password so Django's
            # auth flow still works but the user must go through reset.
            user = User(
                username=email,
                email=email,
                name=name,
                role=UserRoleChoices.CLIENT,
            )
            user.set_unusable_password()
            user.save()

        role = _derive_role(
            financials=financials,
            approvals=approvals,
            orders=orders,
            invite=invite,
            approve_designs=approve_designs,
        )
        perms = default_permissions_for(role)
        # Explicit per-capability overrides win
        perms.update({
            "financials": bool(financials),
            "approvals": bool(approvals),
            "approve_designs": bool(approve_designs or approvals),
            "orders": bool(orders),
            "invite": bool(invite),
        })

        membership, created = ClientMembership.objects.update_or_create(
            user=user,
            client=profile,
            defaults={
                "role": role,
                "permissions": perms,
                "invited_by": caller,
            },
        )

        logger.info(
            "[invite_teammate] client=%s invited=%s role=%s caps=%s",
            profile.id,
            user.id,
            role,
            {k: v for k, v in perms.items() if v},
        )

        return {
            "success": True,
            "created_user": created,
            "user_id": user.id,
            "name": user.name,
            "email": user.email,
            "role": role,
            "capabilities": perms,
            "message": f"Added {user.name} as {role}. They'll get an invite email shortly.",
        }

    async def _arun(
        self,
        name: str,
        email: str,
        financials: bool = False,
        approvals: bool = False,
        approve_designs: bool = False,
        orders: bool = False,
        invite: bool = False,
    ) -> Dict[str, Any]:
        return await sync_to_async(self._run)(
            name=name,
            email=email,
            financials=financials,
            approvals=approvals,
            approve_designs=approve_designs,
            orders=orders,
            invite=invite,
        )


# ---------------------------------------------------------------------------
# GetMyPermissionsTool — client-safe read
# ---------------------------------------------------------------------------


class GetMyPermissionsInput(BaseModel):
    pass


class GetMyPermissionsTool(BaseTool):
    name: str = "get_my_permissions"
    description: str = (
        "Return the current user's capabilities on their client account "
        "(financials, approvals, orders, etc.) plus their role. Use this to "
        "phrase responses honestly — if the user can't place orders, Bravo "
        "should say so and offer to route instead of pretending."
    )
    args_schema: Type[BaseModel] = GetMyPermissionsInput

    def _run(self) -> Dict[str, Any]:
        caller = get_acting_user()
        if caller is None:
            return {"error": "No acting user in context.", "success": False}

        membership = membership_for(caller)
        caps = user_capabilities(caller)

        return {
            "success": True,
            "user_id": caller.id,
            "name": caller.name,
            "role": getattr(membership, "role", None),
            "capabilities": caps,
            "is_client": is_client(caller),
        }

    async def _arun(self) -> Dict[str, Any]:
        return await sync_to_async(self._run)()
