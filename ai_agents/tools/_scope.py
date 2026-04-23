"""
Per-request user scoping for client-facing Bravo tools.

The orchestrator sets the acting user in a contextvar before each tool run;
client-allowlisted tools read it and filter their querysets so a CLIENT user
cannot see another client's data.

Usage in a tool (inside `_run`):

    from ai_agents.tools._scope import scope_queryset_for_user, client_must

    def _run(self, ...):
        # Block writes entirely for CLIENT
        denied = client_must()
        if denied:
            return {"error": denied}

        # Or for reads: filter the queryset
        qs = Project.objects.all()
        qs = scope_queryset_for_user(qs, client_path="client")
        ...

Non-CLIENT users (super_admin, admin, owner, project_manager, …) are
pass-through — the scoping is a no-op.
"""

from __future__ import annotations

import contextvars
import logging
from typing import Optional

from user.constants import UserRoleChoices

logger = logging.getLogger(__name__)


_current_user: contextvars.ContextVar = contextvars.ContextVar(
    "bravo_acting_user", default=None
)

# Persona the orchestrator resolved for the acting user this turn. Only
# set for CLIENT sessions; staff sessions leave it None.
_current_persona: contextvars.ContextVar = contextvars.ContextVar(
    "bravo_acting_persona", default=None
)


def set_acting_persona(persona: Optional[str]):
    """Bind the detected persona for the current turn. Returns a reset token."""
    return _current_persona.set(persona)


def reset_acting_persona(token) -> None:
    try:
        _current_persona.reset(token)
    except ValueError:
        pass


def get_acting_persona() -> Optional[str]:
    """Return the persona for the current turn, or None (staff / unknown)."""
    return _current_persona.get()


# ---------------------------------------------------------------------------
# Context management (called by the orchestrator)
# ---------------------------------------------------------------------------


def set_acting_user(user):
    """Bind the acting user to the current context. Returns a token to reset."""
    return _current_user.set(user)


def reset_acting_user(token) -> None:
    """Restore the previous acting user (use the token from set_acting_user)."""
    try:
        _current_user.reset(token)
    except ValueError:
        # Token from a different context — ignore rather than crash.
        pass


def get_acting_user():
    """Return the currently-bound acting user, or None if unbound."""
    return _current_user.get()


# ---------------------------------------------------------------------------
# Role helpers
# ---------------------------------------------------------------------------


def is_client(user=None) -> bool:
    """True iff the user exists and has role CLIENT."""
    if user is None:
        user = get_acting_user()
    if user is None:
        return False
    return getattr(user, "role", None) == UserRoleChoices.CLIENT


# ---------------------------------------------------------------------------
# Queryset scoping (the single function every client-safe tool calls)
# ---------------------------------------------------------------------------


def scope_queryset_for_user(qs, *, client_path: Optional[str] = "client", user=None):
    """
    Filter a queryset so a CLIENT user sees only their own records.

    Arguments:
        qs: A Django QuerySet. Will be filtered for CLIENT users, returned
            as-is for non-CLIENT users.
        client_path: ORM lookup from the model to the owning client (User).
            Examples:
              - "client"              Project, Bill/Invoice, Opportunity, ProjectProposal
              - "project__client"     Task, ProjectMerchItem, ProjectAsset
              - "user"                models owned by the user directly
            Pass `None` to signal "this model cannot be scoped" — the tool
            is then off-limits for CLIENT users and we return `.none()`.
        user: optional override; defaults to the acting user from context.

    Policy:
        • If user is not CLIENT → pass through (no filter). Staff workflows
          are unaffected.
        • If user is CLIENT and `client_path` is valid → filter by it.
        • If user is CLIENT but we can't determine the path → `.none()`.
          "Fail closed" is the safe default — better to show no results
          than leak cross-client data.

    Never raises. All exceptions collapse to `.none()` with a log line.
    """
    if user is None:
        user = get_acting_user()

    if not is_client(user):
        return qs

    if not client_path:
        logger.warning(
            "scope_queryset_for_user: no client_path given for client user %s; "
            "returning empty queryset (fail-closed).",
            getattr(user, "id", "?"),
        )
        return qs.none()

    try:
        return qs.filter(**{client_path: user})
    except Exception as exc:  # pragma: no cover — defensive
        logger.error(
            "scope_queryset_for_user: filter %s=%s failed on %s: %s",
            client_path,
            getattr(user, "id", "?"),
            qs.model.__name__ if hasattr(qs, "model") else "?",
            exc,
        )
        return qs.none()


def client_must(user=None) -> Optional[str]:
    """
    Guard for write/destructive tools. Returns an error string if the
    acting user is a CLIENT (meaning: block the call), or None to allow.

    Use at the top of a tool's `_run`:

        denied = client_must()
        if denied:
            return {"error": denied}
    """
    if is_client(user):
        return (
            "This action isn't available from your portal. "
            "Reach out to your LFB contact if you need this done."
        )
    return None


def client_owns(instance, *, client_path: str = "client", user=None) -> Optional[str]:
    """
    Verify a specific model instance belongs to the CLIENT user.

    Returns an error string on denial, None on allow. For non-CLIENT users
    this is a no-op (returns None).

    Use for tools that accept an object_id and must ensure the caller
    actually owns that object:

        denied = client_owns(project, client_path="client")
        if denied:
            return {"error": denied}
    """
    if user is None:
        user = get_acting_user()
    if not is_client(user):
        return None
    if instance is None:
        return "Record not found or not accessible."

    try:
        owner = instance
        for part in client_path.split("__"):
            owner = getattr(owner, part, None)
            if owner is None:
                return "This record isn't linked to a client you can access."
        if getattr(owner, "id", None) != getattr(user, "id", None):
            return "This record isn't yours to view."
    except Exception as exc:  # pragma: no cover — defensive
        logger.error("client_owns check failed: %s", exc)
        return "Couldn't verify ownership of this record."
    return None
