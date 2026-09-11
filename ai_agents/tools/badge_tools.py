"""
Badge Tools for AI Agents.

Provides tools for agents to interact with the Badge system:
- GetBadgesTool        — query badges by user/object/type (read-only)
- GetBadgeCountTool    — badge count summary (read-only)
- GetBadgeOptionsTool  — list the interactive resolution options on a badge (read-only)
- CreateBadgeTool      — create a badge (requires HITL approval)
- ResolveBadgeTool     — resolve a badge (requires HITL approval)
- ApplyBadgeOptionTool — run one of a badge's resolution options (requires HITL approval)
"""

from typing import Any, Dict, List, Optional, Type

from asgiref.sync import sync_to_async
from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from ai_agents.tools._scope import client_must, get_acting_user, is_client


def _enrich_parent_badge(badge) -> dict:
    """Return enriched parent object dict for a badge — mirrors serializer logic.

    Pulls the type-specific fields from the parent record so the LLM has
    enough context to understand what's wrong without an extra round-trip.
    """
    from ai_agents.serializers import _enrich_parent_object

    ct = badge.content_type
    parent = badge.parent_object
    base = {
        "type": ct.model,
        "app": ct.app_label,
        "id": badge.object_id,
        "str": str(parent) if parent else None,
    }
    if parent is None:
        return base
    base["detail"] = _enrich_parent_object(ct.app_label, ct.model, parent)
    return base


def _deny_client_badge_access() -> Optional[Dict[str, Any]]:
    """Badges are an internal operations signal, not a client surface.

    The client-facing equivalent is the persona-aware chips + alert banners
    in the portal UI (see `services/client_chips.py`). Tools return empty
    results for CLIENTs rather than erroring, so the agent can keep talking.
    """
    acting = get_acting_user()
    if is_client(acting):
        return {"count": 0, "badges": []}
    return None


# Aliases so the LLM can use natural-language object types and we still
# resolve them to the right Django ContentType.
_OBJECT_TYPE_ALIASES = {
    "co": ("client", "order"),
    "customer_order": ("client", "order"),
    "client_order": ("client", "order"),
    "po": ("purchase_order", "order"),
    "purchase_order": ("purchase_order", "order"),
    "vendor_order": ("purchase_order", "order"),
    "invoice": ("billing", "bill"),
    "bill": ("billing", "bill"),
}


def _resolve_object_types(value: str) -> List[Any]:
    """Return one or more ContentType objects for a free-form ``object_type``.

    Handles three forms:
      • ``"app_label.model"`` (e.g. ``"client.order"``) → exact lookup
      • alias keys above (e.g. ``"co"``, ``"customer_order"``) → exact lookup
      • bare model name (e.g. ``"order"``) → may match multiple apps; we
        return all of them so the caller can ``content_type__in=`` filter.

    Returns ``[]`` if nothing matches; never raises.
    """
    from django.contrib.contenttypes.models import ContentType

    if not value:
        return []
    raw = value.strip().lower()

    # Alias form
    if raw in _OBJECT_TYPE_ALIASES:
        app, model = _OBJECT_TYPE_ALIASES[raw]
        try:
            return [ContentType.objects.get(app_label=app, model=model)]
        except ContentType.DoesNotExist:
            return []

    # Qualified app_label.model form
    if "." in raw:
        app, _, model = raw.partition(".")
        try:
            return [ContentType.objects.get(app_label=app, model=model)]
        except ContentType.DoesNotExist:
            return []

    # Bare model name — may match multiple apps (e.g. "order" → client.order
    # AND purchase_order.order). Return all matches.
    return list(ContentType.objects.filter(model=raw))


# =============================================================================
# GET BADGES
# =============================================================================


class GetBadgesInput(BaseModel):
    user_id: Optional[int] = Field(default=None, description="Filter by badge owner user ID")
    object_type: Optional[str] = Field(
        default=None,
        description=(
            "Filter by parent object type. Use 'customer_order' or 'co' for "
            "client.Order, 'purchase_order' or 'po' for purchase_order.Order, "
            "or qualified 'app_label.model' (e.g. 'client.order'). Bare names "
            "like 'order' will match BOTH apps."
        ),
    )
    object_id: Optional[int] = Field(default=None, description="Filter by parent object ID (requires object_type)")
    badge_type: Optional[str] = Field(default=None, description="Filter by badge type: 'blocking', 'warning', 'info', 'bravo'")
    rule_key: Optional[str] = Field(
        default=None,
        description="Filter by exact rule_key (e.g. 'co_no_task', 'task_no_po', 'co_no_in_hands_date').",
    )
    description_contains: Optional[str] = Field(
        default=None,
        description=(
            "Substring match against the badge description (case-insensitive). "
            "Use this when the user describes the badge in their own words, "
            "e.g. 'production task linked' or 'in-hands date'."
        ),
    )
    include_resolved: bool = Field(default=False, description="Include resolved badges (default: only open)")
    limit: int = Field(default=25, description="Max number of badges to return (default 25, max 100).")


class GetBadgesTool(BaseTool):
    """Get badges filtered by user, object, or type. Read-only."""

    name: str = "get_badges"
    description: str = """
    Get badges (alerts for missing/wrong data). Returns a list of badges
    with their type, description, owner, and status.

    Filters available:
      • user_id              — owner of the badge
      • object_type          — 'customer_order' / 'purchase_order' / 'project'
                               / 'task' / 'bill' / 'shipment' / 'product' /
                               'clientprofile' / 'vendor' / 'projectproposal'.
                               Use 'co'/'po' shortcuts or 'app_label.model'.
      • object_id            — pair with object_type to scope to one record
      • badge_type           — 'blocking' | 'warning' | 'info' | 'bravo'
      • rule_key             — exact rule key (e.g. 'co_no_task')
      • description_contains — fuzzy substring match on the description text
      • include_resolved     — set True to include closed badges in the result
      • limit                — cap rows returned (default 25)

    Read-only. If the bare object_type matches multiple apps (e.g. 'order'
    matches both client.order and purchase_order.order), badges from BOTH
    are returned — disambiguate with 'customer_order' / 'purchase_order'.

    PRESENTATION RULES (always follow):
      • Show the user: id, badge_type, description, hours_open, and the
        parent_object details (parent_object.str + parent_object.detail fields
        like name/status/client/dates). This tells them WHAT is affected and WHY.
      • DO NOT show the user: recommended_agent, rule_key, suggested_tool,
        or any internal routing fields. Those are for agent routing only.
      • If parent_object.detail is present, always include its key fields in
        your response so the user understands the full context of each badge.
    """
    args_schema: Type[BaseModel] = GetBadgesInput

    def _run(
        self,
        user_id: Optional[int] = None,
        object_type: Optional[str] = None,
        object_id: Optional[int] = None,
        badge_type: Optional[str] = None,
        rule_key: Optional[str] = None,
        description_contains: Optional[str] = None,
        include_resolved: bool = False,
        limit: int = 25,
    ) -> Dict[str, Any]:
        return self._get_sync(
            user_id, object_type, object_id, badge_type,
            rule_key, description_contains, include_resolved, limit,
        )

    async def _arun(self, **kwargs) -> Dict[str, Any]:
        return await sync_to_async(self._get_sync)(**kwargs)

    def _get_sync(
        self,
        user_id: Optional[int],
        object_type: Optional[str],
        object_id: Optional[int],
        badge_type: Optional[str],
        rule_key: Optional[str],
        description_contains: Optional[str],
        include_resolved: bool,
        limit: int,
    ) -> Dict[str, Any]:
        from ai_agents.models import Badge

        if (blocked := _deny_client_badge_access()):
            return blocked

        from django.db.models import Q

        qs = Badge.objects.select_related(
            "owner", "content_type", "escalated_to"
        ).prefetch_related("routed_to")

        if not include_resolved:
            qs = qs.filter(resolved_at__isnull=True)

        if user_id:
            qs = qs.filter(
                Q(owner_id=user_id)
                | Q(routed_to__id=user_id)
                | Q(escalated_to_id=user_id)
            ).distinct()

        if object_type:
            cts = _resolve_object_types(object_type)
            if not cts:
                return {"error": f"Unknown object type: {object_type}", "badges": [], "count": 0}
            qs = qs.filter(content_type__in=cts)
            if object_id:
                qs = qs.filter(object_id=object_id)

        if badge_type:
            qs = qs.filter(badge_type=badge_type)

        if rule_key:
            qs = qs.filter(rule_key=rule_key)

        if description_contains:
            qs = qs.filter(description__icontains=description_contains)

        from ai_agents.services.badge_rules import get_rule_metadata

        from ai_agents.serializers import compute_viewer_relationship

        capped = max(1, min(int(limit or 25), 100))
        badges = []
        acting_user = get_acting_user()
        for b in qs.order_by("-created_at")[:capped]:
            meta = get_rule_metadata(b.rule_key)
            viewer_rel, viewer_label = compute_viewer_relationship(b, acting_user)
            badges.append({
                "id": b.id,
                "badge_type": b.badge_type,
                "description": b.description,
                "rule_key": b.rule_key,
                "owner": b.owner.name if b.owner else None,
                "owner_id": b.owner_id,
                "routed_to": [
                    {"id": u.id, "name": u.name, "email": u.email}
                    for u in b.routed_to.all()
                ],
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
                "viewer_relationship": viewer_rel,
                "viewer_relationship_label": viewer_label,
                "hours_open": round(b.hours_open, 1),
                "suggested_action": b.suggested_action or None,
                "created_at": str(b.created_at),
                # Enriched parent: type-specific fields so the LLM understands
                # what record is affected without an extra fetch.
                # Always include parent_object.detail in your response to the user.
                "parent_object": _enrich_parent_badge(b),
                # INTERNAL ROUTING — do NOT present these to the user.
                "_routing": {
                    "recommended_agent": meta["recommended_agent"],
                    "suggested_tool": b.suggested_tool or None,
                },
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

        if is_client(get_acting_user()):
            return {
                "blocking": 0, "warning": 0, "info": 0,
                "bravo_can_help": 0, "total": 0, "needs_attention": 0,
            }

        from django.db.models import Q

        qs = Badge.objects.filter(resolved_at__isnull=True)
        if user_id:
            qs = qs.filter(
                Q(owner_id=user_id)
                | Q(routed_to__id=user_id)
                | Q(escalated_to_id=user_id)
            ).distinct()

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
        from ai_agents.models import Badge

        denied = client_must()
        if denied:
            return {"success": False, "error": denied}

        cts = _resolve_object_types(object_type)
        if not cts:
            return {"success": False, "error": f"Unknown object type: {object_type}"}
        if len(cts) > 1:
            return {
                "success": False,
                "error": (
                    f"Ambiguous object type '{object_type}' — matches "
                    f"{', '.join(c.app_label + '.' + c.model for c in cts)}. "
                    f"Use a qualified name like 'client.order' or "
                    f"'purchase_order.order'."
                ),
            }
        ct = cts[0]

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

        denied = client_must()
        if denied:
            return {"success": False, "error": denied}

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


# =============================================================================
# GET BADGE OPTIONS (read-only)
# =============================================================================


class GetBadgeOptionsInput(BaseModel):
    badge_id: int = Field(description="ID of the badge whose options you want to list")


class GetBadgeOptionsTool(BaseTool):
    """List the interactive resolution options on a badge. Read-only.

    This is the agent-side equivalent of reading the
    ``resolution_options`` field on the badge REST payload. Call it
    BEFORE apply_badge_option so you know which option keys are valid
    and which arguments each one needs.
    """

    name: str = "get_badge_options"
    description: str = (
        "List the resolution options available on a badge. Each option is a "
        "pre-defined multiple-choice action the user can pick to close the gap "
        "(e.g. 'link_existing_co' with arg 'co_id', or 'defer_for_review'). "
        "Returns option key + human-readable label + args_schema describing the "
        "inputs each option needs. Read-only. Call this BEFORE apply_badge_option.\n\n"
        "PRESENTATION RULES: When showing badge details to the user, FIRST present "
        "the affected record info from parent.detail (name, status, client, dates, "
        "etc.) so they understand the context. THEN show what the issue is "
        "(description) and ask what they want to do. "
        "DO NOT show bravo_next_step, delegation_message, recommended_agent, or "
        "remediation_hint to the user — those are internal routing fields only."
    )
    args_schema: Type[BaseModel] = GetBadgeOptionsInput

    def _run(self, badge_id: int) -> Dict[str, Any]:
        return self._get_sync(badge_id)

    async def _arun(self, badge_id: int) -> Dict[str, Any]:
        return await sync_to_async(self._get_sync)(badge_id)

    def _get_sync(self, badge_id: int) -> Dict[str, Any]:
        from ai_agents.models import Badge
        from ai_agents.services.badge_rules import (
            get_options_for_rule,
            get_rule_metadata,
        )

        if is_client(get_acting_user()):
            return {
                "success": False,
                "error": "Badge options aren't available from your portal.",
                "count": 0,
                "options": [],
            }

        try:
            badge = Badge.objects.get(id=badge_id)
        except Badge.DoesNotExist:
            return {"success": False, "error": f"Badge {badge_id} not found"}

        if badge.is_resolved:
            return {
                "success": True,
                "badge_id": badge.id,
                "resolved": True,
                "options": [],
                "message": "Badge is already resolved — no options available",
            }

        import json as _json

        options = get_options_for_rule(badge.rule_key)
        meta = get_rule_metadata(badge.rule_key)
        ct = badge.content_type
        parent_enriched = _enrich_parent_badge(badge)

        recommended_agent = meta["recommended_agent"]
        remediation_hint = meta["remediation_hint"]

        # Aggregate required args from all options so the domain agent knows
        # what data it needs to collect from the user before calling apply.
        seen_args: set = set()
        ask_user_for: list = []
        for opt in options:
            for arg in opt.get("args_schema", []):
                if arg["name"] not in seen_args:
                    seen_args.add(arg["name"])
                    ask_user_for.append({
                        "name": arg["name"],
                        "label": arg.get("label", arg["name"]),
                        "required": arg.get("required", True),
                        "from_option": opt["key"],
                    })

        # Natural-language conversation starter for the domain agent —
        # explains what's wrong and what info to collect from the user.
        parent_str = parent_enriched.get("str") or f"{ct.model} #{badge.object_id}"
        conversation_prompt = (
            f"I need your help resolving a badge (alert #{ badge.id }). "
            f"The issue is: \"{badge.description}\" — affecting {ct.model} "
            f"'{parent_str}'. "
            + (f"Suggested fix: {remediation_hint}. " if remediation_hint else "")
            + (
                f"Please ask the user for: {', '.join(a['label'] for a in ask_user_for)}. "
                if ask_user_for else ""
            )
            + "Once you have the information, apply the fix using your tools. "
            "The badge will auto-resolve when the underlying data is corrected. "
            f"If it doesn't auto-resolve, call resolve_badge with badge_id={badge.id}."
        )

        # Structured JSON context passed to the domain agent so the engine
        # can extract entity IDs into focus via _parse_delegation_context and
        # the domain agent's system prompt can reference the full badge context.
        badge_context_payload = {
            "badge_id": badge.id,
            "rule_key": badge.rule_key,
            "description": badge.description,
            "badge_type": badge.badge_type,
            "remediation_hint": remediation_hint,
            "parent": parent_enriched,
            "options": [
                {"key": o["key"], "label": o["label"], "args_schema": o.get("args_schema", [])}
                for o in options
            ],
        }
        delegation_context = _json.dumps({
            "summary": conversation_prompt,
            "from_agent": "badge_manager",
            "entities": {
                "badge_id": badge.id,
                "object_id": badge.object_id,
            },
            "badge_context": badge_context_payload,
        }, ensure_ascii=False)

        # Tell the LLM exactly what to do next — no ambiguity.
        if recommended_agent:
            bravo_next_step = (
                f"DELEGATE NOW. Emit this exact line and nothing else:\n"
                f"[DELEGATE:{recommended_agent}] {delegation_context}\n"
                f"Do NOT show options to the user. Do NOT write any other text."
            )
        else:
            bravo_next_step = (
                "No recommended agent. Apply defer_for_review or open_in_editor "
                "via apply_badge_option, or ask the user what they'd like to do."
            )

        formatted_options = [
            {
                "key": opt["key"],
                "label": opt["label"],
                "args_schema": opt.get("args_schema", []),
            }
            for opt in options
        ]

        return {
            "success": True,
            "badge_id": badge.id,
            "rule_key": badge.rule_key,
            "description": badge.description,
            "badge_type": badge.badge_type,
            "resolved": False,
            # ── AGENT INSTRUCTION (read this first) ──────────────────────────
            # bravo_next_step tells you exactly what to do. The options[] list
            # below is for the FRONTEND UI only — never recite it to the user.
            # DO NOT show bravo_next_step, delegation_message, or _routing to user.
            "bravo_next_step": bravo_next_step,
            # ─────────────────────────────────────────────────────────────────
            "count": len(formatted_options),
            # options is for FRONTEND UI chips — present choices as natural-language
            # questions, NOT as a raw option list dump.
            "options": formatted_options,
            # Fields the domain agent needs to collect from the user.
            "ask_user_for": ask_user_for,
            # Affected record — ALWAYS show parent.detail to the user so they
            # understand what record is affected and what data is missing.
            "parent": parent_enriched,
            # INTERNAL ROUTING — do NOT present these to the user.
            "_routing": {
                "recommended_agent": recommended_agent,
                "delegation_message": delegation_context,
            },
        }


# =============================================================================
# APPLY BADGE OPTION (requires HITL approval)
# =============================================================================


class ApplyBadgeOptionInput(BaseModel):
    badge_id: int = Field(description="ID of the badge to resolve via an option")
    option_key: str = Field(
        description=(
            "Option key from get_badge_options, e.g. 'link_existing_co', "
            "'set_in_hands_date', 'defer_for_review', 'snooze_7d'"
        )
    )
    args: Optional[Dict[str, Any]] = Field(
        default=None,
        description=(
            "Key/value map of arguments the option needs, e.g. "
            "{'co_id': 42} for link_existing_co, {'date': '2026-05-15'} for "
            "set_in_hands_date. Match the args_schema returned by "
            "get_badge_options. Pass null or omit if the option needs no args."
        ),
    )


class ApplyBadgeOptionTool(BaseTool):
    """Apply a resolution option to a badge. Requires human approval.

    Completes the interactive-badge loop: detect gap → present options →
    user picks one → this tool executes the option atomically and
    resolves the badge. The option handler performs the real-world
    mutation (link FKs, set dates, cancel orders, etc.).
    """

    name: str = "apply_badge_option"
    description: str = (
        "Apply one of a badge's resolution options to close the underlying "
        "gap and resolve the badge in a single atomic step. Examples: pick "
        "'link_existing_co' with {'co_id': 42} to link a Task to a Client "
        "Order; pick 'set_in_hands_date' with {'date': '2026-05-15'}; pick "
        "'defer_for_review' to flag-and-dismiss. Always call get_badge_options "
        "first to discover the valid option keys and their required args. "
        "Requires human approval."
    )
    args_schema: Type[BaseModel] = ApplyBadgeOptionInput

    def _run(
        self,
        badge_id: int,
        option_key: str,
        args: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        return self._apply_sync(badge_id, option_key, args or {})

    async def _arun(
        self,
        badge_id: int,
        option_key: str,
        args: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        return await sync_to_async(self._apply_sync)(
            badge_id, option_key, args or {}
        )

    def _apply_sync(
        self,
        badge_id: int,
        option_key: str,
        args: Dict[str, Any],
    ) -> Dict[str, Any]:
        from ai_agents.models import Badge
        from ai_agents.services.badge_actions import apply_option
        from ai_agents.services.badge_rules import get_options_for_rule

        denied = client_must()
        if denied:
            return {"success": False, "error": denied}

        try:
            badge = Badge.objects.get(id=badge_id)
        except Badge.DoesNotExist:
            return {"success": False, "error": f"Badge {badge_id} not found"}

        success, result, error = apply_option(badge, option_key, args or {})
        if not success:
            # Surface the valid option keys + args schema so the LLM can
            # self-correct without another round-trip to get_badge_options.
            # (Prevents the "agent keeps guessing option_keys" failure mode.)
            valid_options = [
                {
                    "key": o["key"],
                    "label": o["label"],
                    "args_schema": o.get("args_schema", []),
                }
                for o in get_options_for_rule(badge.rule_key)
            ]
            return {
                "success": False,
                "badge_id": badge_id,
                "rule_key": badge.rule_key,
                "option_key_attempted": option_key,
                "error": error,
                "valid_options": valid_options,
            }

        badge.refresh_from_db()
        return {
            "success": True,
            "badge_id": badge.id,
            "option_key": option_key,
            "resolved": badge.is_resolved,
            "result": result,
            "parent_object": _enrich_parent_badge(badge),
        }
