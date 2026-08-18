"""
Team member lookup tools for Bravo staff agents.

Resolves active internal staff (non-CLIENT users) by name or email so agents
can answer "what is Ella working on?" without asking for a numeric user ID.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Type

from asgiref.sync import sync_to_async
from django.db.models import Q
from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from ai_agents.tools._scope import client_must, get_acting_user, is_client
from user.constants import UserRoleChoices
from user.models import User


def staff_user_queryset():
    """Active internal staff — excludes CLIENT portal users."""
    return User.objects.filter(is_active=True).exclude(role=UserRoleChoices.CLIENT)


def _user_to_dict(user: User) -> Dict[str, Any]:
    return {
        "id": user.id,
        "name": user.name,
        "email": user.email,
        "role": user.get_role_display() if hasattr(user, "get_role_display") else user.role,
    }


def _candidate_to_dict(user: User) -> Dict[str, Any]:
    """Public clarification data; deliberately omit numeric IDs."""
    return {
        "name": user.name,
        "email": user.email,
        "role": user.get_role_display() if hasattr(user, "get_role_display") else user.role,
    }


def search_staff_users(query: str, *, limit: int = 10) -> List[User]:
    """Return staff users matching a free-text name or email query."""
    q = (query or "").strip()
    if not q:
        return []

    qs = staff_user_queryset()

    if "@" in q:
        qs = qs.filter(email__iexact=q)
    else:
        exact = qs.filter(name__iexact=q)
        if exact.exists():
            qs = exact
        else:
            qs = qs.filter(Q(name__icontains=q) | Q(email__icontains=q))

    return list(qs.order_by("name")[:limit])


def resolve_staff_user(
    *,
    user_id: Optional[int] = None,
    user_name: Optional[str] = None,
    email: Optional[str] = None,
) -> tuple[Optional[User], Optional[str], Optional[List[Dict[str, Any]]]]:
    """
    Resolve exactly one staff user by id, name, or email.

    Returns (user, error, candidates). When multiple users match a name,
    user is None and candidates holds the ambiguous matches.
    """
    provided = sum(1 for v in (user_id, user_name, email) if v)
    if provided != 1:
        return None, "Provide exactly one of user_id, user_name, or email.", None

    if user_id is not None:
        user = staff_user_queryset().filter(id=user_id).first()
        if not user:
            return None, f"No active staff user found with id={user_id}.", None
        return user, None, None

    if email:
        user = staff_user_queryset().filter(email__iexact=email.strip()).first()
        if not user:
            return None, f"No active staff user found with email={email}.", None
        return user, None, None

    name = (user_name or "").strip()
    if not name:
        return None, "user_name cannot be empty.", None

    matches = search_staff_users(name, limit=6)
    if not matches:
        return None, f"No active staff user found matching name: {name}", None
    if len(matches) > 1:
        # Prefer exact name match when present.
        exact = [u for u in matches if u.name and u.name.lower() == name.lower()]
        if len(exact) == 1:
            return exact[0], None, None
        return (
            None,
            f"Multiple staff users match '{name}'. Ask the user to clarify or pass email.",
            [_user_to_dict(u) for u in matches],
        )
    return matches[0], None, None


class SearchTeamMembersInput(BaseModel):
    query: str = Field(
        description=(
            "Team member name, partial name, or email to search. "
            "Examples: 'Ella', 'Ella Merkel', 'ella@wearelfb.com'."
        )
    )
    limit: int = Field(default=10, description="Maximum results (default 10, max 20)")


class SearchTeamMembersTool(BaseTool):
    """Search active internal staff by name or email."""

    name: str = "search_team_members"
    description: str = """
    Search LFB's active internal team members (staff) by name or email.
    Use this FIRST when the user asks what someone is working on, their tasks,
    projects, or workload — before vault_search or asking for a numeric user ID.
    A unique match returns resolved_user with its id. Multiple matches return
    match_status='ambiguous', candidates, and requires_clarification=True:
    STOP and ask the user which candidate they mean. Never choose a candidate.
    """
    args_schema: Type[BaseModel] = SearchTeamMembersInput

    def _run(self, query: str, limit: int = 10) -> Dict[str, Any]:
        return self._search_sync(query, min(limit, 20))

    async def _arun(self, query: str, limit: int = 10) -> Dict[str, Any]:
        return await sync_to_async(self._search_sync)(query, min(limit, 20))

    def _search_sync(self, query: str, limit: int) -> Dict[str, Any]:
        denied = client_must()
        if denied:
            return {"error": denied}

        acting = get_acting_user()
        if acting is None:
            return {"error": "No acting user bound — cannot search team members."}

        q = (query or "").strip()
        if not q:
            return {"error": "query is required — pass a name or email."}

        matches = search_staff_users(q, limit=limit)
        if not matches:
            return {
                "query": q,
                "match_status": "not_found",
                "count": 0,
                "team_members": [],
                "resolved_user": None,
                "requires_clarification": False,
                "message": f"No active staff user found matching '{q}'.",
            }

        if len(matches) > 1:
            candidates = [_candidate_to_dict(u) for u in matches]
            return {
                "query": q,
                "match_status": "ambiguous",
                "count": len(matches),
                "candidates": candidates,
                "resolved_user": None,
                "requires_clarification": True,
                "clarification_question": (
                    f"I found {len(matches)} team members matching '{q}'. "
                    "Which one do you mean? "
                    + "; ".join(
                        f"{candidate['name']} ({candidate['email']})"
                        for candidate in candidates
                    )
                ),
                "instruction": (
                    "STOP. Do not call any task/project/work tool and do not "
                    "select a candidate. Ask clarification_question verbatim."
                ),
            }

        resolved = _user_to_dict(matches[0])
        return {
            "query": q,
            "match_status": "unique",
            "count": 1,
            "team_members": [resolved],
            "resolved_user": resolved,
            "requires_clarification": False,
            "hint": (
                "For tasks, call search_tasks(assignee_id=resolved_user.id). "
                "The resolved user ID is not a task ID; never pass it to "
                "get_task_details."
            ),
        }


# ---------------------------------------------------------------------------
# Flag for LFB account team (staff write — HITL-gated)
# ---------------------------------------------------------------------------


_ACCOUNT_TEAM_FALLBACK_PRIORITY = {
    UserRoleChoices.OWNER: 0,
    UserRoleChoices.ADMIN: 1,
    UserRoleChoices.SUPER_ADMIN: 2,
    UserRoleChoices.PROJECT_MANAGER: 3,
}


def resolve_account_team_recipient(
    asker,
    *,
    project_id: Optional[int] = None,
) -> tuple[Optional[User], Optional[str], Optional[str]]:
    """
    Resolve an internal LFB staff recipient for an account-team flag.

    There is no account-manager FK on clients today. Order:
      1. asker's `superior` (direct manager)
      2. project assignees when project_id is set (PMs first)
      3. an active owner / admin / super_admin / PM, excluding the asker

    Returns (user, resolution_reason, error).
    """
    if asker is None:
        return None, None, "No acting user in context."

    asker_id = getattr(asker, "id", None)
    superior_id = getattr(asker, "superior_id", None)
    if superior_id:
        superior = (
            staff_user_queryset()
            .filter(id=superior_id)
            .exclude(id=asker_id)
            .first()
        )
        if superior:
            return superior, "direct_manager", None

    if project_id:
        from project.models import Project

        project = Project.objects.filter(pk=project_id).first()
        if project is not None:
            assignee_ids = list(project.assignees.values_list("id", flat=True))
            assignees = list(
                staff_user_queryset()
                .filter(id__in=assignee_ids)
                .exclude(id=asker_id)
            )
            pms = [
                user
                for user in assignees
                if user.role == UserRoleChoices.PROJECT_MANAGER
            ]
            if pms:
                return pms[0], "project_assignee", None
            if assignees:
                return assignees[0], "project_assignee", None

    candidates = list(
        staff_user_queryset()
        .filter(role__in=_ACCOUNT_TEAM_FALLBACK_PRIORITY.keys())
        .exclude(id=asker_id)
    )
    candidates.sort(
        key=lambda user: (
            _ACCOUNT_TEAM_FALLBACK_PRIORITY.get(user.role, 99),
            user.id,
        )
    )
    if candidates:
        return candidates[0], "account_team_fallback", None

    return (
        None,
        None,
        (
            "Couldn't find an LFB account-team recipient. No manager, "
            "project assignee, or owner/admin is available. Nothing was flagged."
        ),
    )


class FlagForAccountTeamInput(BaseModel):
    reason: str = Field(
        description=(
            "What to flag and why. Include the user's request and any "
            "hours/task/project context from this conversation."
        )
    )
    project_id: Optional[int] = Field(
        default=None,
        description="Optional project id used to pick a project assignee.",
    )


class FlagForAccountTeamTool(BaseTool):
    """Notify an internal LFB staff recipient via in-app Notification."""

    name: str = "flag_for_account_team"
    description: str = (
        "Flag a follow-up for the LFB account team (internal staff). "
        "Creates an in-app Notification for a resolved recipient: the "
        "asker's manager, else a project assignee, else an owner/admin. "
        "Do NOT use flag_for_teammate — that tool is for CLIENT portal "
        "teammates only. NEVER tell the user you flagged something unless "
        "this tool returns success. Quote recipient name, channel, and "
        "flag_id from the result. If it returns an error, say so honestly."
    )
    args_schema: Type[BaseModel] = FlagForAccountTeamInput

    def _run(
        self, reason: str, project_id: Optional[int] = None
    ) -> Dict[str, Any]:
        return self._flag_sync(reason, project_id)

    async def _arun(
        self, reason: str, project_id: Optional[int] = None
    ) -> Dict[str, Any]:
        return await sync_to_async(self._flag_sync)(reason, project_id)

    def _flag_sync(
        self, reason: str, project_id: Optional[int] = None
    ) -> Dict[str, Any]:
        if is_client():
            return {
                "success": False,
                "error": (
                    "This tool is for LFB staff. Client users should use "
                    "flag_for_teammate to reach a teammate on their account."
                ),
            }

        asker = get_acting_user()
        if asker is None:
            return {"success": False, "error": "No acting user in context."}

        if not (reason or "").strip():
            return {"success": False, "error": "Flag reason can't be empty."}

        recipient, resolution, error = resolve_account_team_recipient(
            asker, project_id=project_id
        )
        if error or recipient is None:
            return {
                "success": False,
                "error": error
                or (
                    "Couldn't find an LFB account-team recipient. "
                    "Nothing was flagged."
                ),
            }

        from notification.utils import send_notification

        asker_name = asker.name or asker.email
        recipient_name = recipient.name or recipient.email
        message = (
            f"{asker_name} ({asker.email}) flagged this for the LFB "
            f"account team via Bravo.\n\n{reason.strip()}"
        )
        notification = send_notification(
            title=f"Bravo flag from {asker_name}",
            message=message,
            content_object=asker,
            users=[recipient],
        )

        return {
            "success": True,
            "flag_id": notification.id,
            "channel": "in-app notification",
            "recipient": _user_to_dict(recipient),
            "resolution": resolution,
            "message": (
                f"Flagged for {recipient_name} via in-app notification "
                f"(id={notification.id})."
            ),
        }
