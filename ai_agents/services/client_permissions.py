"""
Client-portal permission helpers (Phase 2).

Centralizes three questions every client-facing tool needs to answer:

1. What capabilities does this CLIENT user have?    → `user_capabilities`
2. Which tenant (ClientProfile) owns their data?     → `tenant_profile_for`
3. Which User owns that tenant (the Owner)?          → `tenant_owner_for`
4. Who on the team can do X (e.g. billing)?          → `teammate_for_capability`

The first three are called on every tool invocation — they're cached on a
per-turn contextvar so we don't re-query for each tool in the loop. Cache
is cleared by the orchestrator via `clear_capabilities_cache()` between
turns.
"""

from __future__ import annotations

import contextvars
import logging
from typing import Optional

from user.constants import UserRoleChoices

logger = logging.getLogger(__name__)


# Per-turn memoization. Keyed by user.id → (capabilities, tenant_profile_id,
# owner_user_id). Reset between turns — the orchestrator calls
# `clear_capabilities_cache()` on each new user turn.
_TURN_CACHE: contextvars.ContextVar[dict] = contextvars.ContextVar(
    "bravo_capabilities_turn_cache",
    default=None,
)


_EMPTY_CAPS: dict[str, bool] = {
    "financials": False,
    "approvals": False,
    "approve_designs": False,
    "orders": False,
    "invite": False,
    "customize": False,
}


def _is_client(user) -> bool:
    if user is None:
        return False
    return getattr(user, "role", None) == UserRoleChoices.CLIENT


def _cache() -> dict:
    existing = _TURN_CACHE.get()
    if existing is None:
        fresh: dict = {}
        _TURN_CACHE.set(fresh)
        return fresh
    return existing


def clear_capabilities_cache() -> None:
    """Reset the per-turn memoization. Called by the orchestrator on new turn."""
    _TURN_CACHE.set(None)


def _fetch_membership(user):
    """Return the user's active ClientMembership, or None."""
    from client.models import ClientMembership

    try:
        return (
            ClientMembership.objects.select_related("client", "client__user")
            .filter(user=user, is_active=True)
            .order_by("role")  # 'owner' < 'viewer' alphabetically; owner wins ties
            .first()
        )
    except Exception as exc:  # pragma: no cover — defensive
        logger.warning("client_permissions: membership lookup failed for user %s: %s", getattr(user, "id", "?"), exc)
        return None


def _load(user) -> dict:
    """Resolve + cache the user's tenancy/capability view for this turn."""
    if not _is_client(user):
        return {"membership": None, "profile": None, "owner": None, "caps": None}

    cache = _cache()
    uid = getattr(user, "id", None)
    if uid is not None and uid in cache:
        return cache[uid]

    membership = _fetch_membership(user)

    profile = None
    owner = None
    caps = dict(_EMPTY_CAPS)

    if membership is not None:
        profile = membership.client
        owner = getattr(profile, "user", None)
        caps = membership.effective_permissions()
    else:
        # Fallback: user has role=CLIENT but no membership row (pre-backfill
        # edge case). Treat them as their own Owner — historical behavior.
        try:
            profile = getattr(user, "client_profile", None)
            owner = user if profile is not None else None
            if profile is not None:
                # Without a membership, grant Owner-level caps so they can
                # keep using the portal until a proper membership is created.
                caps = {k: True for k in _EMPTY_CAPS}
        except Exception as exc:
            logger.debug("client_permissions: fallback lookup failed: %s", exc)

    entry = {"membership": membership, "profile": profile, "owner": owner, "caps": caps}
    if uid is not None:
        cache[uid] = entry
    return entry


def user_capabilities(user) -> dict[str, bool]:
    """Return the user's merged capability dict.

    For CLIENT users this reflects their ClientMembership (role defaults +
    per-user overrides). For non-CLIENT users returns an all-True dict — the
    permissions gate is a client-facing concept, staff are unconstrained.
    """
    if not _is_client(user):
        return {k: True for k in _EMPTY_CAPS}
    return dict(_load(user)["caps"])


def has_capability(user, capability: str) -> bool:
    """Shortcut: is this capability granted for this user?"""
    if capability not in _EMPTY_CAPS:
        logger.warning("unknown capability key %r — denying", capability)
        return False
    return bool(user_capabilities(user).get(capability, False))


def tenant_profile_for(user):
    """Return the ClientProfile the user is a member of, or None."""
    if not _is_client(user):
        return None
    return _load(user)["profile"]


def tenant_owner_for(user):
    """Return the User who owns the tenant (ClientProfile.user).

    For existing CLIENT queries that filter by `client=user`, a Manager /
    Coordinator / Viewer has to resolve to the Owner User so they see the
    same data. That's what this returns.
    """
    if not _is_client(user):
        return user
    owner = _load(user)["owner"]
    return owner or user


def membership_for(user):
    """Return the user's active ClientMembership, or None."""
    if not _is_client(user):
        return None
    return _load(user)["membership"]


def teammate_for_capability(user, capability: str):
    """Find a teammate on the same tenant who has `capability`.

    Returns the first matching `User` (preferring Owner, then Manager,
    then others), or `None` if nobody on the team has it — in which
    case the caller should fall back to the account manager.
    """
    if capability not in _EMPTY_CAPS:
        return None

    profile = tenant_profile_for(user)
    if profile is None:
        return None

    from client.models import ClientMembership

    try:
        # Pull every active membership on the profile so we can pick the
        # best candidate. `select_related("user")` avoids N+1 on .name.
        memberships = list(
            ClientMembership.objects.filter(client=profile, is_active=True)
            .select_related("user")
        )
    except Exception as exc:  # pragma: no cover — defensive
        logger.warning("teammate_for_capability: query failed: %s", exc)
        return None

    # Rank: Owner > Manager > Coordinator > Viewer. Within rank, first created.
    rank = {"owner": 0, "manager": 1, "coordinator": 2, "viewer": 3}
    memberships.sort(key=lambda m: (rank.get(m.role, 9), m.created_at or 0))

    asker_id = getattr(user, "id", None)
    for m in memberships:
        if getattr(m.user, "id", None) == asker_id:
            continue  # the asker is never the answer
        if m.has_capability(capability):
            return m.user

    return None


def billing_contact_for(user):
    """Shortcut for the common 'who handles billing on this account?' redirect."""
    return teammate_for_capability(user, "financials")
