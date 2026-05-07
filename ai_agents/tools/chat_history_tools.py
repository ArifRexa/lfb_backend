"""
Chat History Tools for AI Agents.

Lets internal staff (Owner / Project Manager / Admin / Super Admin) ask Bravo
to read another user's BusinessSession chat history — same scoping the API
applies in `BusinessSessionViewSet.get_queryset`. CLIENTs are blocked outright
(they should never see another user's chats). Non-manager staff (e.g. Jr.
Designer) only see their own.

Read-only — no HITL.
"""

from typing import Any, Dict, List, Optional, Type

from asgiref.sync import sync_to_async
from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from ai_agents.tools._scope import get_acting_user, is_client
from user.constants import UserRoleChoices


_MANAGER_ROLES = {
    UserRoleChoices.SUPER_ADMIN,
    UserRoleChoices.ADMIN,
    UserRoleChoices.OWNER,
    UserRoleChoices.PROJECT_MANAGER,
}


def _resolve_target_user(user_id: Optional[int], email: Optional[str]):
    """Return (user, error). Exactly one of user_id/email must be set."""
    from user.models import User

    if not user_id and not email:
        return None, "Provide either user_id or email."
    if user_id and email:
        return None, "Pass user_id OR email, not both."

    try:
        if user_id:
            return User.objects.get(id=user_id), None
        return User.objects.get(email__iexact=email), None
    except User.DoesNotExist:
        ident = f"id={user_id}" if user_id else f"email={email}"
        return None, f"User not found ({ident})."


def _can_read_user_chats(caller, target_user_id: int) -> Optional[str]:
    """Return None if allowed, else an error string."""
    if caller is None:
        return "No acting user bound — cannot authorize chat read."
    if is_client(caller):
        return "Chat history isn't available from your portal."
    role = getattr(caller, "role", None)
    if role in _MANAGER_ROLES:
        return None
    if getattr(caller, "id", None) == target_user_id:
        return None
    return (
        "Only Owner / Project Manager / Admin can read other users' chat "
        "history. You can only read your own."
    )


# =============================================================================
# GET USER CHAT SESSIONS
# =============================================================================


class GetUserChatSessionsInput(BaseModel):
    user_id: Optional[int] = Field(
        default=None,
        description="Target user's ID. Pass user_id OR email, not both.",
    )
    email: Optional[str] = Field(
        default=None,
        description="Target user's email (case-insensitive). Pass user_id OR email.",
    )
    limit: int = Field(
        default=20,
        description="Max sessions to return (1-100). Newest first.",
    )
    include_deleted: bool = Field(
        default=False,
        description="Include soft-deleted sessions (default: False).",
    )
    status: Optional[str] = Field(
        default=None,
        description="Optional filter: 'active', 'completed', 'abandoned', or 'error'.",
    )


class GetUserChatSessionsTool(BaseTool):
    """List a user's Bravo chat sessions. Read-only."""

    name: str = "get_user_chat_sessions"
    description: str = (
        "List Bravo chat sessions for a target user (by user_id or email). "
        "Returns newest-first sessions with id, session_id, title, status, "
        "current_agent, message_count, started_at, last_activity_at. "
        "Read-only. Owner / Project Manager / Admin / Super Admin can read "
        "any user's sessions; everyone else can only read their own. "
        "Use this BEFORE get_chat_session_messages to find the session you "
        "want to inspect."
    )
    args_schema: Type[BaseModel] = GetUserChatSessionsInput

    def _run(self, **kwargs) -> Dict[str, Any]:
        return self._get_sync(**kwargs)

    async def _arun(self, **kwargs) -> Dict[str, Any]:
        return await sync_to_async(self._get_sync)(**kwargs)

    def _get_sync(
        self,
        user_id: Optional[int] = None,
        email: Optional[str] = None,
        limit: int = 20,
        include_deleted: bool = False,
        status: Optional[str] = None,
    ) -> Dict[str, Any]:
        from ai_agents.models import BusinessSession

        caller = get_acting_user()

        target, err = _resolve_target_user(user_id, email)
        if err:
            return {"success": False, "error": err, "sessions": []}

        denied = _can_read_user_chats(caller, target.id)
        if denied:
            return {"success": False, "error": denied, "sessions": []}

        limit = max(1, min(int(limit or 20), 100))

        qs = BusinessSession.objects.filter(user=target)
        if not include_deleted:
            qs = qs.filter(is_deleted=False)
        if status:
            valid = {c[0] for c in BusinessSession.Status.choices}
            if status not in valid:
                return {
                    "success": False,
                    "error": f"Invalid status '{status}'. Use one of: {sorted(valid)}.",
                    "sessions": [],
                }
            qs = qs.filter(status=status)

        qs = qs.order_by("-last_activity_at")[:limit]

        sessions: List[Dict[str, Any]] = []
        for s in qs:
            sessions.append({
                "id": s.id,
                "session_id": s.session_id,
                "title": s.title or s.generate_title_from_first_message(),
                "status": s.status,
                "current_agent": s.current_agent,
                "message_count": s.message_count,
                "is_deleted": s.is_deleted,
                "started_at": str(s.started_at),
                "last_activity_at": str(s.last_activity_at),
            })

        return {
            "success": True,
            "user": {"id": target.id, "name": target.name, "email": target.email},
            "count": len(sessions),
            "sessions": sessions,
        }


# =============================================================================
# GET CHAT SESSION MESSAGES (detail or summary)
# =============================================================================


class GetChatSessionMessagesInput(BaseModel):
    session_id: str = Field(
        description=(
            "Session identifier. Accepts either the BusinessSession primary key "
            "(integer as string) or the UUID-style session_id from the API."
        ),
    )
    summary: bool = Field(
        default=False,
        description=(
            "If True, return a compact summary (counts by role/agent, first user "
            "message, last assistant message, time range). If False, return the "
            "full transcript."
        ),
    )
    limit: int = Field(
        default=200,
        description="Max messages to return when summary=False (1-500).",
    )
    role: Optional[str] = Field(
        default=None,
        description="Optional role filter: 'user', 'assistant', 'system', 'tool'.",
    )


class GetChatSessionMessagesTool(BaseTool):
    """Read messages of a Bravo chat session — full or summary. Read-only."""

    name: str = "get_chat_session_messages"
    description: str = (
        "Read the messages of a Bravo chat session (by pk or session_id). "
        "Pass summary=True for a compact overview (counts, first user msg, "
        "last assistant msg, time range), or summary=False for the full "
        "transcript ordered by sequence_number. Read-only. Same role gate as "
        "get_user_chat_sessions: Owner / PM / Admin can read any session; "
        "others only their own."
    )
    args_schema: Type[BaseModel] = GetChatSessionMessagesInput

    def _run(self, **kwargs) -> Dict[str, Any]:
        return self._get_sync(**kwargs)

    async def _arun(self, **kwargs) -> Dict[str, Any]:
        return await sync_to_async(self._get_sync)(**kwargs)

    def _get_sync(
        self,
        session_id: str,
        summary: bool = False,
        limit: int = 200,
        role: Optional[str] = None,
    ) -> Dict[str, Any]:
        from ai_agents.models import BusinessSession, BusinessMessage

        caller = get_acting_user()

        session = self._lookup_session(session_id)
        if session is None:
            return {"success": False, "error": f"Session not found: {session_id}"}

        denied = _can_read_user_chats(caller, session.user_id)
        if denied:
            return {"success": False, "error": denied}

        if role:
            valid = {c[0] for c in BusinessMessage.Role.choices}
            if role not in valid:
                return {
                    "success": False,
                    "error": f"Invalid role '{role}'. Use one of: {sorted(valid)}.",
                }

        messages_qs = BusinessMessage.objects.filter(session=session)
        if role:
            messages_qs = messages_qs.filter(role=role)
        messages_qs = messages_qs.order_by("sequence_number")

        session_meta = {
            "id": session.id,
            "session_id": session.session_id,
            "title": session.title or session.generate_title_from_first_message(),
            "status": session.status,
            "current_agent": session.current_agent,
            "user": {
                "id": session.user_id,
                "name": getattr(session.user, "name", None),
                "email": getattr(session.user, "email", None),
            },
            "started_at": str(session.started_at),
            "last_activity_at": str(session.last_activity_at),
        }

        if summary:
            return {
                "success": True,
                "session": session_meta,
                "summary": self._build_summary(messages_qs),
            }

        limit = max(1, min(int(limit or 200), 500))
        messages = []
        for m in messages_qs[:limit]:
            messages.append({
                "id": m.id,
                "sequence_number": m.sequence_number,
                "role": m.role,
                "agent_name": m.agent_name,
                "content": m.content,
                "tool_calls": m.tool_calls or [],
                "tool_call_id": m.tool_call_id,
                "timestamp": str(m.timestamp),
            })

        return {
            "success": True,
            "session": session_meta,
            "count": len(messages),
            "total": messages_qs.count(),
            "messages": messages,
        }

    @staticmethod
    def _lookup_session(session_id: str):
        from ai_agents.models import BusinessSession

        if session_id is None:
            return None
        sid = str(session_id).strip()
        if not sid:
            return None

        # Numeric → primary key, else session_id (UUID-style).
        if sid.isdigit():
            return BusinessSession.objects.select_related("user").filter(pk=int(sid)).first()
        return BusinessSession.objects.select_related("user").filter(session_id=sid).first()

    @staticmethod
    def _build_summary(messages_qs) -> Dict[str, Any]:
        from collections import Counter

        from ai_agents.models import BusinessMessage

        total = messages_qs.count()
        if total == 0:
            return {
                "total_messages": 0,
                "by_role": {},
                "by_agent": {},
                "first_user_message": None,
                "last_assistant_message": None,
                "first_message_at": None,
                "last_message_at": None,
            }

        role_counts: Counter = Counter()
        agent_counts: Counter = Counter()
        first_at = None
        last_at = None
        # One pass — limit to a reasonable cap so we don't blow up on huge sessions.
        for m in messages_qs.only(
            "role", "agent_name", "timestamp"
        ).iterator(chunk_size=500):
            role_counts[m.role] += 1
            if m.agent_name:
                agent_counts[m.agent_name] += 1
            if first_at is None:
                first_at = m.timestamp
            last_at = m.timestamp

        first_user = (
            messages_qs.filter(role=BusinessMessage.Role.USER)
            .order_by("sequence_number")
            .first()
        )
        last_asst = (
            messages_qs.filter(role=BusinessMessage.Role.ASSISTANT)
            .order_by("-sequence_number")
            .first()
        )

        def _preview(msg, max_chars: int = 400):
            if not msg:
                return None
            content = (msg.content or "").strip()
            if len(content) > max_chars:
                content = content[:max_chars] + "…"
            return {
                "sequence_number": msg.sequence_number,
                "agent_name": msg.agent_name,
                "content": content,
                "timestamp": str(msg.timestamp),
            }

        return {
            "total_messages": total,
            "by_role": dict(role_counts),
            "by_agent": dict(agent_counts),
            "first_user_message": _preview(first_user),
            "last_assistant_message": _preview(last_asst),
            "first_message_at": str(first_at) if first_at else None,
            "last_message_at": str(last_at) if last_at else None,
        }
