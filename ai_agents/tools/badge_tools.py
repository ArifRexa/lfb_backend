"""
Badge Tools for AI Agents.

Provides tools for agents to interact with the Badge system:
- GetBadgesTool        — query badges by user/object/type (read-only)
- GetBadgeCountTool    — badge count summary (read-only)
- CreateBadgeTool      — create a badge (requires HITL approval)
- ResolveBadgeTool     — resolve a badge (requires HITL approval)
"""

from typing import Any, Dict, List, Optional, Type

from asgiref.sync import sync_to_async
from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field


# =============================================================================
# GET BADGES
# =============================================================================


class GetBadgesInput(BaseModel):
    user_id: Optional[int] = Field(default=None, description="Filter by badge owner user ID")
    object_type: Optional[str] = Field(default=None, description="Filter by parent object type (e.g. 'project', 'task', 'order', 'bill')")
    object_id: Optional[int] = Field(default=None, description="Filter by parent object ID (requires object_type)")
    badge_type: Optional[str] = Field(default=None, description="Filter by badge type: 'blocking', 'warning', 'info', 'bravo'")
    include_resolved: bool = Field(default=False, description="Include resolved badges (default: only open)")


class GetBadgesTool(BaseTool):
    """Get badges filtered by user, object, or type. Read-only."""

    name: str = "get_badges"
    description: str = """
    Get badges (alerts for missing/wrong data). Returns a list of badges
    with their type, description, owner, and status.
    Can filter by user, object, type, or resolved status.
    Read-only.
    """
    args_schema: Type[BaseModel] = GetBadgesInput

    def _run(
        self,
        user_id: Optional[int] = None,
        object_type: Optional[str] = None,
        object_id: Optional[int] = None,
        badge_type: Optional[str] = None,
        include_resolved: bool = False,
    ) -> Dict[str, Any]:
        return self._get_sync(user_id, object_type, object_id, badge_type, include_resolved)

    async def _arun(self, **kwargs) -> Dict[str, Any]:
        return await sync_to_async(self._get_sync)(**kwargs)

    def _get_sync(
        self,
        user_id: Optional[int],
        object_type: Optional[str],
        object_id: Optional[int],
        badge_type: Optional[str],
        include_resolved: bool,
    ) -> Dict[str, Any]:
        from django.contrib.contenttypes.models import ContentType

        from ai_agents.models import Badge

        qs = Badge.objects.select_related("owner", "content_type", "escalated_to")

        if not include_resolved:
            qs = qs.filter(resolved_at__isnull=True)

        if user_id:
            qs = qs.filter(owner_id=user_id)

        if object_type and object_id:
            try:
                ct = ContentType.objects.get(model=object_type)
                qs = qs.filter(content_type=ct, object_id=object_id)
            except ContentType.DoesNotExist:
                return {"error": f"Unknown object type: {object_type}", "badges": []}
        elif object_type:
            try:
                ct = ContentType.objects.get(model=object_type)
                qs = qs.filter(content_type=ct)
            except ContentType.DoesNotExist:
                return {"error": f"Unknown object type: {object_type}", "badges": []}

        if badge_type:
            qs = qs.filter(badge_type=badge_type)

        badges = []
        for b in qs.order_by("-created_at")[:25]:
            badges.append({
                "id": b.id,
                "badge_type": b.badge_type,
                "description": b.description,
                "rule_key": b.rule_key,
                "owner": b.owner.name if b.owner else None,
                "owner_id": b.owner_id,
                "object_type": b.content_type.model,
                "object_id": b.object_id,
                "resolved": b.is_resolved,
                "resolved_at": str(b.resolved_at) if b.resolved_at else None,
                "resolution_method": b.resolution_method or None,
                "resolution_note": b.resolution_note or None,
                "escalated": b.escalated,
                "escalated_at": str(b.escalated_at) if b.escalated_at else None,
                "escalated_to": b.escalated_to.name if b.escalated_to else None,
                "escalated_to_id": b.escalated_to_id,
                "hours_open": round(b.hours_open, 1),
                "suggested_action": b.suggested_action or None,
                "suggested_tool": b.suggested_tool or None,
                "created_at": str(b.created_at),
            })

        return {"count": qs.count(), "badges": badges}


# =============================================================================
# GET BADGE COUNT
# =============================================================================


class GetBadgeCountInput(BaseModel):
    user_id: Optional[int] = Field(default=None, description="User ID (defaults to all users if not provided)")


class GetBadgeCountTool(BaseTool):
    """Get badge count summary. Read-only."""

    name: str = "get_badge_count"
    description: str = """
    Get a summary count of open badges, grouped by type.
    Returns: blocking, warning, info, bravo_can_help, total, needs_attention.
    Read-only.
    """
    args_schema: Type[BaseModel] = GetBadgeCountInput

    def _run(self, user_id: Optional[int] = None) -> Dict[str, Any]:
        return self._get_sync(user_id)

    async def _arun(self, user_id: Optional[int] = None) -> Dict[str, Any]:
        return await sync_to_async(self._get_sync)(user_id)

    def _get_sync(self, user_id: Optional[int]) -> Dict[str, Any]:
        from django.db.models import Case, Count, IntegerField, When

        from ai_agents.models import Badge

        qs = Badge.objects.filter(resolved_at__isnull=True)
        if user_id:
            qs = qs.filter(owner_id=user_id)

        counts = qs.aggregate(
            blocking=Count(Case(When(badge_type="blocking", then=1), output_field=IntegerField())),
            warning=Count(Case(When(badge_type="warning", then=1), output_field=IntegerField())),
            info=Count(Case(When(badge_type="info", then=1), output_field=IntegerField())),
            bravo_can_help=Count(Case(When(badge_type="bravo", then=1), output_field=IntegerField())),
            total=Count("id"),
        )
        counts["needs_attention"] = counts["blocking"] + counts["warning"]
        return counts


# =============================================================================
# CREATE BADGE (requires HITL approval)
# =============================================================================


class CreateBadgeInput(BaseModel):
    object_type: str = Field(description="Parent object type: 'project', 'task', 'order', 'bill'")
    object_id: int = Field(description="Parent object ID")
    badge_type: str = Field(description="Badge type: 'blocking', 'warning', 'info', 'bravo'")
    description: str = Field(description="Human-readable description of what's missing/wrong")
    owner_id: int = Field(description="User ID of the badge owner (person responsible)")
    rule_key: str = Field(default="manual", description="Rule key (use 'manual' for manually created badges)")
    suggested_action: Optional[str] = Field(default=None, description="What Bravo suggests to resolve (for 'bravo' type)")
    suggested_tool: Optional[str] = Field(default=None, description="Tool Bravo would use to resolve")


class CreateBadgeTool(BaseTool):
    """Create a badge on an object. Requires human approval."""

    name: str = "create_badge"
    description: str = """
    Create a badge (alert) on a project, task, PO, or invoice.
    Use when Bravo identifies something missing or wrong that a team member
    needs to address. Requires human approval.
    """
    args_schema: Type[BaseModel] = CreateBadgeInput

    def _run(self, **kwargs) -> Dict[str, Any]:
        return self._create_sync(**kwargs)

    async def _arun(self, **kwargs) -> Dict[str, Any]:
        return await sync_to_async(self._create_sync)(**kwargs)

    def _create_sync(
        self,
        object_type: str,
        object_id: int,
        badge_type: str,
        description: str,
        owner_id: int,
        rule_key: str = "manual",
        suggested_action: Optional[str] = None,
        suggested_tool: Optional[str] = None,
    ) -> Dict[str, Any]:
        from django.contrib.contenttypes.models import ContentType

        from ai_agents.models import Badge

        try:
            ct = ContentType.objects.get(model=object_type)
        except ContentType.DoesNotExist:
            return {"success": False, "error": f"Unknown object type: {object_type}"}

        # Check for duplicate
        if Badge.objects.filter(
            content_type=ct,
            object_id=object_id,
            rule_key=rule_key,
            resolved_at__isnull=True,
        ).exists():
            return {"success": False, "error": f"Open badge with rule_key '{rule_key}' already exists on this object"}

        badge = Badge(
            badge_type=badge_type,
            content_type=ct,
            object_id=object_id,
            description=description,
            rule_key=rule_key,
            owner_id=owner_id,
            suggested_action=suggested_action or "",
            suggested_tool=suggested_tool or "",
        )
        badge.save()

        return {
            "success": True,
            "badge_id": badge.id,
            "badge_type": badge.badge_type,
            "description": badge.description,
            "owner_id": badge.owner_id,
        }


# =============================================================================
# RESOLVE BADGE (requires HITL approval)
# =============================================================================


class ResolveBadgeInput(BaseModel):
    badge_id: int = Field(description="ID of the badge to resolve")
    resolution_note: str = Field(default="", description="Optional note explaining the resolution")


class ResolveBadgeTool(BaseTool):
    """Resolve (close) a badge. Requires human approval."""

    name: str = "resolve_badge"
    description: str = """
    Resolve a badge, marking it as handled. Use when Bravo has resolved
    the underlying issue or when a team member confirms it's done.
    Requires human approval.
    """
    args_schema: Type[BaseModel] = ResolveBadgeInput

    def _run(self, badge_id: int, resolution_note: str = "") -> Dict[str, Any]:
        return self._resolve_sync(badge_id, resolution_note)

    async def _arun(self, badge_id: int, resolution_note: str = "") -> Dict[str, Any]:
        return await sync_to_async(self._resolve_sync)(badge_id, resolution_note)

    def _resolve_sync(self, badge_id: int, resolution_note: str) -> Dict[str, Any]:
        from ai_agents.models import Badge

        try:
            badge = Badge.objects.get(id=badge_id)
        except Badge.DoesNotExist:
            return {"success": False, "error": f"Badge {badge_id} not found"}

        if badge.is_resolved:
            return {"success": False, "error": f"Badge {badge_id} is already resolved"}

        badge.resolve(method="bravo", note=resolution_note)
        return {
            "success": True,
            "badge_id": badge.id,
            "description": badge.description,
            "resolution_method": "bravo",
        }
