"""
Rule-based action proposal engine for Fireflies context items (Phase 2 §2d).
"""

from __future__ import annotations

SCOPE_WARNING_TYPES = frozenset(
    {"scope_change", "budget_signal", "personnel_change"},
)

SKIP_ACTION = {"action_key": "skip", "label": "Skip", "is_default": False}


class FirefliesContextActionProposalService:
    """Propose action chips for each enriched extracted item."""

    @classmethod
    def enrich_proposed_actions(cls, injection) -> int:
        items = list(injection.extracted_items or [])
        for item in items:
            item["proposed_actions"] = cls._propose_for_item(item)
            item["scope_warning"] = cls._scope_warning(item)
        injection.extracted_items = items
        injection.save(update_fields=["extracted_items", "updated_at"])
        return len(items)

    @classmethod
    def _scope_warning(cls, item: dict) -> bool:
        action_type = item.get("action_type") or ""
        return action_type in SCOPE_WARNING_TYPES

    @classmethod
    def _propose_for_item(cls, item: dict) -> list[dict]:
        action_type = item.get("action_type") or "information"
        matched = item.get("matched_object")
        model = matched.get("content_type") if matched else None
        app_label = matched.get("app_label") if matched else None
        routing = item.get("routing_group") or "unmatched"

        proposals = cls._rules_for(action_type, app_label, model, routing)
        if not any(p["action_key"] == "skip" for p in proposals):
            proposals.append(dict(SKIP_ACTION))
        if proposals and not any(p.get("is_default") for p in proposals):
            proposals[0]["is_default"] = True
        return proposals

    @classmethod
    def _rules_for(
        cls,
        action_type: str,
        app_label: str | None,
        model: str | None,
        routing: str,
    ) -> list[dict]:
        if routing == "unmatched" or not model:
            return cls._unmatched_actions(action_type)

        if model == "badge":
            return cls._badge_actions(action_type)
        if model == "task":
            return cls._task_actions(action_type)
        if model == "project":
            return cls._project_actions(action_type)
        if model == "order" and app_label == "client":
            return cls._client_order_actions(action_type)
        if model == "order" and app_label == "purchase_order":
            return cls._purchase_order_actions(action_type)
        if model == "proposal":
            return cls._proposal_actions(action_type)
        if model == "contentitem":
            return cls._content_item_actions(action_type)
        if model == "concept":
            return cls._concept_actions(action_type)
        return cls._generic_actions(action_type)

    @classmethod
    def _badge_actions(cls, action_type: str) -> list[dict]:
        base = [
            {"action_key": "resolve_badge", "label": "Resolve badge", "is_default": True},
            {"action_key": "add_note_to_badge", "label": "Add note", "is_default": False},
            {"action_key": "snooze_badge", "label": "Snooze badge 5 days", "is_default": False},
        ]
        if action_type == "vendor_confirmation":
            base.insert(
                0,
                {
                    "action_key": "resolve_badge",
                    "label": "Resolve badge with confirmation",
                    "is_default": True,
                },
            )
        return base

    @classmethod
    def _task_actions(cls, action_type: str) -> list[dict]:
        if action_type in ("approval", "status_change"):
            return [
                {
                    "action_key": "mark_task_completed",
                    "label": "Mark completed",
                    "is_default": True,
                },
                {
                    "action_key": "mark_task_approved",
                    "label": "Mark approved",
                    "is_default": False,
                },
                {"action_key": "add_task_note", "label": "Add note", "is_default": False},
            ]
        if action_type == "revision_request":
            return [
                {
                    "action_key": "request_task_revision",
                    "label": "Request revision",
                    "is_default": True,
                },
                {"action_key": "add_task_note", "label": "Add change note", "is_default": False},
            ]
        if action_type == "timeline_signal":
            return [
                {
                    "action_key": "update_task_due_date",
                    "label": "Update due date",
                    "is_default": True,
                },
                {"action_key": "add_task_note", "label": "Add note", "is_default": False},
            ]
        if action_type == "task_creation":
            return [
                {
                    "action_key": "create_task",
                    "label": "Create task",
                    "is_default": True,
                },
                {"action_key": "add_task_note", "label": "Add note", "is_default": False},
            ]
        if action_type == "follow_up":
            return [
                {
                    "action_key": "create_follow_up",
                    "label": "Create follow-up reminder",
                    "is_default": True,
                },
                {
                    "action_key": "create_task",
                    "label": "Create task",
                    "is_default": False,
                },
                {"action_key": "add_task_note", "label": "Add note", "is_default": False},
            ]
        return cls._generic_actions(action_type)

    @classmethod
    def _project_actions(cls, action_type: str) -> list[dict]:
        if action_type == "scope_change":
            return [
                {
                    "action_key": "create_upsell_opportunity",
                    "label": "Create upsell opportunity",
                    "is_default": True,
                },
                {
                    "action_key": "flag_for_review",
                    "label": "Flag for review",
                    "is_default": False,
                },
                {
                    "action_key": "add_to_project_notes",
                    "label": "Add to project notes",
                    "is_default": False,
                },
            ]
        if action_type in ("budget_signal", "personnel_change"):
            return [
                {
                    "action_key": "flag_for_review",
                    "label": "Flag for review",
                    "is_default": True,
                },
                {
                    "action_key": "add_to_project_notes",
                    "label": "Add to project notes",
                    "is_default": False,
                },
            ]
        if action_type == "follow_up":
            return [
                {
                    "action_key": "create_follow_up",
                    "label": "Create follow-up reminder",
                    "is_default": True,
                },
                {
                    "action_key": "create_task",
                    "label": "Create task",
                    "is_default": False,
                },
                {
                    "action_key": "add_to_project_notes",
                    "label": "Add to project notes",
                    "is_default": False,
                },
            ]
        return [
            {
                "action_key": "add_to_project_notes",
                "label": "Add to project notes",
                "is_default": True,
            },
            {
                "action_key": "create_task",
                "label": "Create task",
                "is_default": False,
            },
        ]

    @classmethod
    def _client_order_actions(cls, action_type: str) -> list[dict]:
        if action_type in ("scope_change", "status_change"):
            return [
                {
                    "action_key": "flag_change_order",
                    "label": "Flag potential ChangeOrder",
                    "is_default": True,
                },
                {
                    "action_key": "add_to_order_notes",
                    "label": "Add to order notes",
                    "is_default": False,
                },
            ]
        return [
            {
                "action_key": "add_to_order_notes",
                "label": "Add to order notes",
                "is_default": True,
            },
            {"action_key": "flag_change_order", "label": "Flag for review", "is_default": False},
        ]

    @classmethod
    def _purchase_order_actions(cls, action_type: str) -> list[dict]:
        if action_type == "vendor_confirmation":
            return [
                {
                    "action_key": "update_po_ship_date",
                    "label": "Update expected ship date",
                    "is_default": True,
                },
                {
                    "action_key": "resolve_related_badge",
                    "label": "Clear follow-up badge",
                    "is_default": False,
                },
            ]
        return [
            {
                "action_key": "add_po_note",
                "label": "Add PO note",
                "is_default": True,
            },
        ]

    @classmethod
    def _proposal_actions(cls, action_type: str) -> list[dict]:
        return [
            {
                "action_key": "add_to_proposal_context",
                "label": "Add to proposal context",
                "is_default": True,
            },
            {
                "action_key": "add_to_project_notes",
                "label": "Add to notes",
                "is_default": False,
            },
        ]

    @classmethod
    def _content_item_actions(cls, action_type: str) -> list[dict]:
        if action_type in ("approval", "status_change"):
            return [
                {
                    "action_key": "approve_content_item",
                    "label": "Approve (ready to deploy)",
                    "is_default": True,
                },
                {"action_key": "add_content_note", "label": "Add note", "is_default": False},
            ]
        if action_type == "rejection":
            return [
                {
                    "action_key": "reject_content_item",
                    "label": "Reject",
                    "is_default": True,
                },
                {"action_key": "add_content_note", "label": "Add note", "is_default": False},
            ]
        if action_type == "revision_request":
            return [
                {
                    "action_key": "request_content_revision",
                    "label": "Request revision",
                    "is_default": True,
                },
                {
                    "action_key": "add_content_note",
                    "label": "Add change note",
                    "is_default": False,
                },
            ]
        return [
            {
                "action_key": "add_content_note",
                "label": "Add note",
                "is_default": True,
            },
        ]

    @classmethod
    def _concept_actions(cls, action_type: str) -> list[dict]:
        if action_type in ("approval", "status_change"):
            return [
                {
                    "action_key": "approve_concept",
                    "label": "Approve concept",
                    "is_default": True,
                },
                {"action_key": "add_content_note", "label": "Add note", "is_default": False},
            ]
        if action_type == "rejection":
            return [
                {
                    "action_key": "reject_concept",
                    "label": "Reject concept",
                    "is_default": True,
                },
                {"action_key": "add_content_note", "label": "Add note", "is_default": False},
            ]
        if action_type == "revision_request":
            return [
                {
                    "action_key": "request_content_revision",
                    "label": "Request revision",
                    "is_default": True,
                },
                {
                    "action_key": "add_content_note",
                    "label": "Add change note",
                    "is_default": False,
                },
            ]
        return [
            {
                "action_key": "add_content_note",
                "label": "Add note",
                "is_default": True,
            },
        ]

    @classmethod
    def _unmatched_actions(cls, action_type: str) -> list[dict]:
        if action_type == "task_creation":
            return [
                {"action_key": "create_task", "label": "Create task", "is_default": True},
                {
                    "action_key": "add_to_project_notes",
                    "label": "Add to project notes",
                    "is_default": False,
                },
            ]
        if action_type == "follow_up":
            return [
                {
                    "action_key": "create_follow_up",
                    "label": "Create follow-up reminder",
                    "is_default": True,
                },
                {"action_key": "create_task", "label": "Create task", "is_default": False},
                {
                    "action_key": "add_to_project_notes",
                    "label": "Add to project notes",
                    "is_default": False,
                },
            ]
        return [
            {"action_key": "create_task", "label": "Create task", "is_default": False},
            {
                "action_key": "add_to_project_notes",
                "label": "Add to project notes",
                "is_default": False,
            },
        ]

    @classmethod
    def _generic_actions(cls, action_type: str) -> list[dict]:
        if action_type == "follow_up":
            return [
                {
                    "action_key": "create_follow_up",
                    "label": "Create follow-up reminder",
                    "is_default": True,
                },
                {"action_key": "add_note", "label": "Add note", "is_default": False},
            ]
        return [
            {
                "action_key": "add_note",
                "label": "Add note",
                "is_default": True,
            },
        ]
