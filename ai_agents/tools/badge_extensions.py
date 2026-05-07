"""
Extension tools for Badge system AI agent coverage.

Adds:
- GetBlockingBadgesTool     — list blocking badges gating a project/task/order/bill
- GetBravoHelpBadgesTool    — list 'bravo' badges where Bravo can auto-resolve
- EscalateBadgeTool         — escalate a stuck blocking badge (HITL)
- ResolveBadgesBulkTool     — resolve multiple badges in one atomic call (HITL)
- ReassignBadgeOwnerTool    — reassign a badge to a different owner (HITL)

Read tools are safe for all domain agents; write tools should be HITL-gated
and typically only exposed on the dashboard/supervisor agent.
"""

from typing import Any, Dict, List, Optional, Type

from asgiref.sync import sync_to_async
from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.utils import timezone
from pydantic import BaseModel, Field
from langchain_core.tools import BaseTool

from ai_agents.tools._scope import client_must, get_acting_user, is_client


def _client_empty_badges() -> Optional[Dict[str, Any]]:
    """Badge-read tools uniformly return empty for CLIENT users.

    The client surface for 'things that need you' is the chips endpoint,
    not the raw Badge objects.
    """
    if is_client(get_acting_user()):
        return {"count": 0, "badges": []}
    return None


# ---------------------------------------------------------------------------
# Blocking badges (read)
# ---------------------------------------------------------------------------


class GetBlockingBadgesInput(BaseModel):
    object_type: str = Field(
        description="Parent object type: 'project', 'task', 'order', 'bill', etc."
    )
    object_id: int = Field(description="Parent object ID")


class GetBlockingBadgesTool(BaseTool):
    name: str = "get_blocking_badges"
    description: str = (
        "List unresolved BLOCKING badges gating a specific object. "
        "Use before advancing a stage: if this returns non-empty, the transition "
        "is blocked. Read-only."
    )
    args_schema: Type[BaseModel] = GetBlockingBadgesInput

    def _run(self, object_type: str, object_id: int) -> Dict[str, Any]:
        return self._sync(object_type, object_id)

    async def _arun(self, object_type: str, object_id: int) -> Dict[str, Any]:
        return await sync_to_async(self._sync)(object_type, object_id)

    def _sync(self, object_type: str, object_id: int) -> Dict[str, Any]:
        from ai_agents.models import Badge

        if (empty := _client_empty_badges()):
            return {**empty, "object_type": object_type, "object_id": object_id, "can_advance": True}

        try:
            ct = ContentType.objects.get(model=object_type)
        except ContentType.DoesNotExist:
            return {"error": f"Unknown object type: {object_type}", "badges": []}

        qs = Badge.objects.select_related("owner").filter(
            content_type=ct,
            object_id=object_id,
            badge_type="blocking",
            resolved_at__isnull=True,
        )
        badges = [
            {
                "id": b.id,
                "rule_key": b.rule_key,
                "description": b.description,
                "owner": b.owner.name if b.owner else None,
                "owner_id": b.owner_id,
                "hours_open": round(b.hours_open, 1),
                "escalated": b.escalated,
            }
            for b in qs.order_by("-created_at")
        ]
        return {
            "object_type": object_type,
            "object_id": object_id,
            "count": len(badges),
            "can_advance": len(badges) == 0,
            "badges": badges,
        }


# ---------------------------------------------------------------------------
# Bravo-help badges (read)
# ---------------------------------------------------------------------------


class GetBravoHelpBadgesInput(BaseModel):
    object_type: Optional[str] = Field(
        default=None, description="Optional filter by object type"
    )
    owner_id: Optional[int] = Field(
        default=None, description="Optional filter by badge owner"
    )
    limit: int = Field(default=25, description="Max badges to return")


class GetBravoHelpBadgesTool(BaseTool):
    name: str = "get_bravo_help_badges"
    description: str = (
        "List 'bravo' badges where Bravo has a suggested_action/suggested_tool "
        "that could auto-resolve the issue. Read-only."
    )
    args_schema: Type[BaseModel] = GetBravoHelpBadgesInput

    def _run(
        self,
        object_type: Optional[str] = None,
        owner_id: Optional[int] = None,
        limit: int = 25,
    ) -> Dict[str, Any]:
        return self._sync(object_type, owner_id, min(int(limit or 25), 50))

    async def _arun(
        self,
        object_type: Optional[str] = None,
        owner_id: Optional[int] = None,
        limit: int = 25,
    ) -> Dict[str, Any]:
        return await sync_to_async(self._sync)(
            object_type, owner_id, min(int(limit or 25), 50)
        )

    def _sync(
        self, object_type: Optional[str], owner_id: Optional[int], limit: int
    ) -> Dict[str, Any]:
        from ai_agents.models import Badge

        if (empty := _client_empty_badges()):
            return empty

        qs = Badge.objects.select_related("owner", "content_type").filter(
            badge_type="bravo",
            resolved_at__isnull=True,
        )
        if object_type:
            try:
                ct = ContentType.objects.get(model=object_type)
                qs = qs.filter(content_type=ct)
            except ContentType.DoesNotExist:
                return {"error": f"Unknown object type: {object_type}", "badges": []}
        if owner_id is not None:
            qs = qs.filter(owner_id=owner_id)

        badges = []
        for b in qs.order_by("-created_at")[:limit]:
            badges.append(
                {
                    "id": b.id,
                    "rule_key": b.rule_key,
                    "description": b.description,
                    "object_type": b.content_type.model,
                    "object_id": b.object_id,
                    "owner": b.owner.name if b.owner else None,
                    "owner_id": b.owner_id,
                    "suggested_action": b.suggested_action or None,
                    "suggested_tool": b.suggested_tool or None,
                    "hours_open": round(b.hours_open, 1),
                }
            )
        return {"count": len(badges), "badges": badges}


# ---------------------------------------------------------------------------
# Escalate badge (write)
# ---------------------------------------------------------------------------


class EscalateBadgeInput(BaseModel):
    badge_id: int = Field(description="ID of the badge to escalate")
    escalate_to_user_id: int = Field(
        description="User ID that receives the escalation"
    )
    reason: str = Field(
        default="", description="Optional reason / note for the escalation"
    )


class EscalateBadgeTool(BaseTool):
    name: str = "escalate_badge"
    description: str = (
        "Escalate a blocking badge to a specific user (e.g. a manager). "
        "Requires approval."
    )
    args_schema: Type[BaseModel] = EscalateBadgeInput

    def _run(
        self, badge_id: int, escalate_to_user_id: int, reason: str = ""
    ) -> Dict[str, Any]:
        return self._sync(badge_id, escalate_to_user_id, reason)

    async def _arun(
        self, badge_id: int, escalate_to_user_id: int, reason: str = ""
    ) -> Dict[str, Any]:
        return await sync_to_async(self._sync)(
            badge_id, escalate_to_user_id, reason
        )

    def _sync(
        self, badge_id: int, escalate_to_user_id: int, reason: str
    ) -> Dict[str, Any]:
        from ai_agents.models import Badge
        from user.models import User

        denied = client_must()
        if denied:
            return {"success": False, "error": denied}

        try:
            badge = Badge.objects.get(id=badge_id)
        except Badge.DoesNotExist:
            return {"success": False, "error": f"Badge {badge_id} not found"}
        if badge.is_resolved:
            return {"success": False, "error": "Badge is already resolved"}
        try:
            target = User.objects.get(id=escalate_to_user_id)
        except User.DoesNotExist:
            return {
                "success": False,
                "error": f"User {escalate_to_user_id} not found",
            }

        badge.escalate(target)
        if reason:
            note_suffix = f"\n[escalation reason] {reason}"
            badge.resolution_note = (badge.resolution_note or "") + note_suffix
            badge.save(update_fields=["resolution_note", "updated_at"])

        return {
            "success": True,
            "badge_id": badge.id,
            "escalated_to": target.name,
            "escalated_to_id": target.id,
            "escalated_at": str(badge.escalated_at),
        }


# ---------------------------------------------------------------------------
# Bulk resolve (write)
# ---------------------------------------------------------------------------


class ResolveBadgesBulkInput(BaseModel):
    badge_ids: List[int] = Field(description="List of badge IDs to resolve")
    resolution_note: str = Field(
        default="", description="Optional note recorded on each resolution"
    )


class ResolveBadgesBulkTool(BaseTool):
    name: str = "resolve_badges_bulk"
    description: str = (
        "Resolve multiple open badges in one atomic call. Requires approval."
    )
    args_schema: Type[BaseModel] = ResolveBadgesBulkInput

    def _run(self, badge_ids: List[int], resolution_note: str = "") -> Dict[str, Any]:
        return self._sync(badge_ids, resolution_note)

    async def _arun(
        self, badge_ids: List[int], resolution_note: str = ""
    ) -> Dict[str, Any]:
        return await sync_to_async(self._sync)(badge_ids, resolution_note)

    def _sync(
        self, badge_ids: List[int], resolution_note: str
    ) -> Dict[str, Any]:
        from ai_agents.models import Badge

        denied = client_must()
        if denied:
            return {"success": False, "error": denied}

        if not badge_ids:
            return {"success": False, "error": "badge_ids is empty"}

        resolved: List[int] = []
        skipped: List[Dict[str, Any]] = []
        with transaction.atomic():
            badges = list(Badge.objects.filter(id__in=badge_ids))
            found_ids = {b.id for b in badges}
            for bid in badge_ids:
                if bid not in found_ids:
                    skipped.append({"badge_id": bid, "reason": "not found"})
            for b in badges:
                if b.is_resolved:
                    skipped.append({"badge_id": b.id, "reason": "already resolved"})
                    continue
                b.resolve(method="bravo", note=resolution_note)
                resolved.append(b.id)

        return {
            "success": True,
            "resolved_count": len(resolved),
            "resolved_ids": resolved,
            "skipped": skipped,
        }


# ---------------------------------------------------------------------------
# Reassign owner (write)
# ---------------------------------------------------------------------------


class ReassignBadgeOwnerInput(BaseModel):
    badge_id: int = Field(description="ID of the badge")
    new_owner_id: int = Field(description="User ID of the new owner")


class ReassignBadgeOwnerTool(BaseTool):
    name: str = "reassign_badge_owner"
    description: str = (
        "Change the owner (person responsible) of an open badge. Requires approval."
    )
    args_schema: Type[BaseModel] = ReassignBadgeOwnerInput

    def _run(self, badge_id: int, new_owner_id: int) -> Dict[str, Any]:
        return self._sync(badge_id, new_owner_id)

    async def _arun(self, badge_id: int, new_owner_id: int) -> Dict[str, Any]:
        return await sync_to_async(self._sync)(badge_id, new_owner_id)

    def _sync(self, badge_id: int, new_owner_id: int) -> Dict[str, Any]:
        from ai_agents.models import Badge
        from user.models import User

        denied = client_must()
        if denied:
            return {"success": False, "error": denied}

        try:
            badge = Badge.objects.select_related("owner").get(id=badge_id)
        except Badge.DoesNotExist:
            return {"success": False, "error": f"Badge {badge_id} not found"}
        if badge.is_resolved:
            return {"success": False, "error": "Badge is already resolved"}
        try:
            new_owner = User.objects.get(id=new_owner_id)
        except User.DoesNotExist:
            return {"success": False, "error": f"User {new_owner_id} not found"}

        old_owner = badge.owner
        badge.owner = new_owner
        badge.save(update_fields=["owner", "updated_at"])
        return {
            "success": True,
            "badge_id": badge.id,
            "old_owner": old_owner.name if old_owner else None,
            "old_owner_id": old_owner.id if old_owner else None,
            "new_owner": new_owner.name,
            "new_owner_id": new_owner.id,
        }
