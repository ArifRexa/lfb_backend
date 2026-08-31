"""
Execute user-confirmed Fireflies context injection actions.

Preview → Confirm → Execute: mutations happen only after apply API confirmation.
"""

from __future__ import annotations

import logging
import re

from django.utils import timezone

from ai_agents.models import Badge
from ai_agents.services.badge_actions import apply_option
from ai_agents.services.fireflies_context_apply_validation import (
    ApplyValidationError,
    validate_apply_selection,
)
from client.models import Order as ClientOrder
from integration.models import (
    FirefliesContextInjection,
    FirefliesContextInjectionStatus,
)
from project.constants import TaskStatusChoices
from project.models import Project, Task
from purchase_order.models import Order as PurchaseOrder
from quoting.models import Proposal

logger = logging.getLogger(__name__)

VENDOR_COST_PATTERN = re.compile(
    r"(margin|vendor cost|unit cost|\$\d+|\d+%\s*margin)",
    re.IGNORECASE,
)


class FirefliesContextExecutionService:
    """Apply confirmed item actions and record audit trail."""

    @classmethod
    def apply_injection(
        cls,
        injection: FirefliesContextInjection,
        *,
        user,
        selections: list[dict],
        retain_for_context: bool = False,
    ) -> dict:
        applied: list[dict] = []
        skipped: list[dict] = []
        errors: list[dict] = []
        already_applied = {
            item.get("item_id")
            for item in (injection.confirmed_items or [])
            if item.get("applied_at")
        }

        item_map = {
            item.get("item_id"): item
            for item in (injection.extracted_items or [])
        }

        for sel in selections:
            item_id = sel.get("item_id")
            action_key = (sel.get("action_key") or "").strip()
            if not item_id:
                continue
            if item_id in already_applied:
                skipped.append({"item_id": item_id, "reason": "already_applied"})
                continue

            source_item = item_map.get(item_id)
            if not source_item:
                errors.append({"item_id": item_id, "error": "item_not_found"})
                continue

            if action_key == "skip" or not action_key:
                skipped.append({"item_id": item_id, "action_key": "skip"})
                cls._record_confirmed(
                    injection,
                    source_item,
                    sel,
                    user,
                    result={"skipped": True},
                )
                continue

            try:
                matched = validate_apply_selection(injection, source_item, sel)
            except ApplyValidationError as exc:
                errors.append({"item_id": item_id, "error": str(exc)})
                continue

            try:
                result = cls._execute_action(
                    action_key=action_key,
                    matched_object=matched,
                    item=source_item,
                    selection=sel,
                    injection=injection,
                    user=user,
                )
                applied.append({"item_id": item_id, "action_key": action_key, "result": result})
                cls._record_confirmed(injection, source_item, sel, user, result=result)
            except Exception as exc:
                logger.exception("Fireflies context apply failed for item %s", item_id)
                errors.append({"item_id": item_id, "error": str(exc)})

        meta = injection.metadata or {}
        if retain_for_context:
            meta["retain_for_context"] = True
            meta["library_search_text"] = cls.build_library_search_text(injection)
        injection.metadata = meta

        if applied:
            injection.status = FirefliesContextInjectionStatus.CONFIRMED
        elif skipped and not errors:
            injection.status = FirefliesContextInjectionStatus.SKIPPED
        injection.confirmed_at = timezone.now()
        injection.confirmed_by = user
        injection.save(
            update_fields=[
                "confirmed_items",
                "status",
                "confirmed_at",
                "confirmed_by",
                "metadata",
                "updated_at",
            ],
        )

        return {
            "applied_count": len(applied),
            "skipped_count": len(skipped),
            "error_count": len(errors),
            "applied": applied,
            "skipped": skipped,
            "errors": errors,
            "status": injection.status,
        }

    @classmethod
    def _record_confirmed(
        cls,
        injection,
        source_item: dict,
        selection: dict,
        user,
        result: dict,
    ) -> None:
        meeting = injection.meeting
        record = {
            "item_id": source_item.get("item_id"),
            "statement": source_item.get("statement"),
            "speaker": selection.get("speaker") or source_item.get("speaker"),
            "timestamp": source_item.get("timestamp"),
            "action_key": selection.get("action_key"),
            "matched_object": selection.get("matched_object") or source_item.get("matched_object"),
            "assignee_id": selection.get("assignee_id"),
            "confirmed_by_id": user.id,
            "meeting_db_id": meeting.id,
            "fireflies_id": meeting.fireflies_id,
            "transcript_url": meeting.meeting_url,
            "applied_at": timezone.now().isoformat(),
            "result": result,
        }
        confirmed = list(injection.confirmed_items or [])
        confirmed.append(record)
        injection.confirmed_items = confirmed

    @classmethod
    def _execute_action(
        cls,
        *,
        action_key: str,
        matched_object: dict | None,
        item: dict,
        selection: dict,
        injection,
        user,
    ) -> dict:
        if not matched_object and action_key not in (
            "create_task",
            "create_follow_up",
            "create_upsell_opportunity",
            "skip",
        ):
            raise ValueError("matched_object required for this action")

        note_text = cls._build_note(item, injection)
        if cls._is_client_visible_target(matched_object) and VENDOR_COST_PATTERN.search(
            note_text,
        ):
            note_text = cls._strip_vendor_cost(note_text)

        app_label = matched_object.get("app_label") if matched_object else None
        model = matched_object.get("content_type") if matched_object else None
        object_id = matched_object.get("object_id") if matched_object else None

        if action_key == "resolve_badge":
            badge = Badge.objects.get(pk=object_id)
            badge.resolve(method="bravo", note=note_text)
            return {"badge_id": badge.id, "resolved": True}

        if action_key == "snooze_badge":
            badge = Badge.objects.get(pk=object_id)
            days = int(selection.get("snooze_days") or 5)
            ok, result, err = apply_option(badge, "snooze_badge", {"days": days})
            if not ok:
                raise ValueError(err or "snooze failed")
            return result

        if action_key == "add_note_to_badge":
            badge = Badge.objects.get(pk=object_id)
            badge.resolution_note = (badge.resolution_note or "") + f"\n{note_text}"
            badge.save(update_fields=["resolution_note", "updated_at"])
            return {"badge_id": badge.id}

        if action_key in ("mark_task_completed", "mark_task_approved"):
            task = Task.objects.get(pk=object_id)
            new_status = (
                TaskStatusChoices.COMPLETED
                if action_key == "mark_task_completed"
                else TaskStatusChoices.AWAITING_APPROVAL
            )
            return cls._update_task_status(task, new_status, note_text)

        if action_key == "request_task_revision":
            task = Task.objects.get(pk=object_id)
            return cls._update_task_status(
                task,
                TaskStatusChoices.REVISIONS_REQUIRED,
                note_text,
            )

        if action_key == "update_task_due_date":
            task = Task.objects.get(pk=object_id)
            due = selection.get("due_date")
            if due:
                task.due_at = due
                task.save(update_fields=["due_at", "updated_at"])
            return {"task_id": task.id, "due_at": str(task.due_at) if task.due_at else None}

        if action_key in ("add_task_note", "add_note"):
            if model == "task":
                task = Task.objects.get(pk=object_id)
                task.description = (task.description or "") + f"\n\n{note_text}"
                task.save(update_fields=["description", "updated_at"])
                return {"task_id": task.id}

        if action_key == "add_to_project_notes":
            project = cls._resolve_project(injection, matched_object)
            if not project:
                raise ValueError("No project for notes")
            project.description = (project.description or "") + f"\n\n{note_text}"
            project.save(update_fields=["description", "updated_at"])
            return {"project_id": project.id}

        if action_key == "add_to_order_notes":
            order = ClientOrder.objects.get(pk=object_id)
            notes = order.ai_processing_notes or {}
            notes.setdefault("fireflies_context_notes", []).append(note_text)
            order.ai_processing_notes = notes
            order.save(update_fields=["ai_processing_notes", "updated_at"])
            return {"order_id": order.id}

        if action_key == "flag_change_order":
            order = ClientOrder.objects.get(pk=object_id)
            notes = order.ai_processing_notes or {}
            notes["change_order_flag"] = note_text
            order.ai_processing_notes = notes
            order.save(update_fields=["ai_processing_notes", "updated_at"])
            return {"order_id": order.id, "flagged": True}

        if action_key == "add_to_proposal_context":
            proposal = Proposal.objects.get(pk=object_id)
            proposal.revision_comment = (
                (proposal.revision_comment or "") + f"\n{note_text}"
            ).strip()
            proposal.save(update_fields=["revision_comment", "updated_at"])
            return {"proposal_id": proposal.id}

        if action_key == "update_po_ship_date":
            po = PurchaseOrder.objects.get(pk=object_id)
            due = selection.get("due_date")
            if due:
                po.due_date = due
                po.save(update_fields=["due_date", "updated_at"])
            return {"purchase_order_id": po.id}

        if action_key == "add_po_note":
            po = PurchaseOrder.objects.get(pk=object_id)
            po.message_to_vendor = (po.message_to_vendor or "") + f"\n{note_text}"
            po.save(update_fields=["message_to_vendor", "updated_at"])
            return {"purchase_order_id": po.id}

        if action_key == "resolve_related_badge":
            badge = Badge.objects.filter(
                content_type__app_label=app_label,
                object_id=object_id,
                resolved_at__isnull=True,
            ).first()
            if badge:
                badge.resolve(method="bravo", note=note_text)
                return {"badge_id": badge.id}
            return {"resolved": False}

        if action_key == "flag_for_review":
            from django.contrib.contenttypes.models import ContentType

            from ai_agents.models import BadgeType

            project = cls._resolve_project(injection, matched_object)
            if not project:
                raise ValueError("project required to flag for review")
            project_ct = ContentType.objects.get_for_model(Project)
            badge = Badge.objects.create(
                badge_type=BadgeType.WARNING,
                description=f"Fireflies scope review: {item.get('statement', '')[:200]}",
                rule_key="fireflies_context_scope_review",
                content_type=project_ct,
                object_id=project.pk,
                owner=user,
            )
            return {"badge_id": badge.id, "flagged": True}

        if action_key == "create_task":
            project = cls._resolve_project(injection, matched_object)
            if not project:
                raise ValueError("project required to create task")
            name = selection.get("task_name") or item.get("statement", "")[:120]
            task = Task.objects.create(
                project=project,
                name=name,
                description=note_text,
                status=TaskStatusChoices.AWAITING_APPROVAL,
                is_ai_generated=True,
            )
            assignee_id = selection.get("assignee_id")
            if assignee_id:
                task.assignee_id = assignee_id
                task.save(update_fields=["assignee", "updated_at"])
            return {"task_id": task.id, "project_id": project.id}

        if action_key == "create_follow_up":
            project = cls._resolve_project(injection, matched_object)
            if not project:
                raise ValueError("project required to create follow-up")
            statement = (item.get("statement") or "Follow-up").strip()
            name = selection.get("task_name") or f"Follow-up: {statement[:100]}"
            due = selection.get("due_date")
            task = Task.objects.create(
                project=project,
                name=name,
                description=note_text,
                status=TaskStatusChoices.AWAITING_APPROVAL,
                is_ai_generated=True,
            )
            if due:
                task.due_at = due
                task.save(update_fields=["due_at", "updated_at"])
            return {
                "task_id": task.id,
                "project_id": project.id,
                "due_at": str(task.due_at) if task.due_at else None,
                "follow_up": True,
            }

        if action_key == "create_upsell_opportunity":
            from project.constants import OpportunityStatusChoices
            from project.models import Opportunity

            project = cls._resolve_project(injection, matched_object)
            if not project or not project.client_id:
                raise ValueError("project with client required to create upsell opportunity")
            title = selection.get("opportunity_title") or item.get("statement", "")[:200]
            if not title:
                title = "Upsell opportunity from meeting"
            opportunity_type = cls._infer_upsell_opportunity_type(item)
            opp = Opportunity.objects.create(
                client=project.client,
                title=title,
                opportunity_type=opportunity_type,
                scope_summary=note_text,
                source="fireflies_context",
                is_net_new=False,
                needs_proposal=True,
                status=OpportunityStatusChoices.NEW,
                project=project,
                notes=(
                    f"Upsell identified from Fireflies context injection "
                    f"#{injection.id} on {injection.meeting.title or injection.meeting.fireflies_id}"
                ),
            )
            return {
                "opportunity_id": opp.id,
                "code": opp.full_code,
                "title": opp.title,
                "project_id": project.id,
            }

        if action_key == "approve_content_item":
            from social.constants import ContentStatusChoices
            from social.models import ContentItem
            from social.status_machines import transition_content_item

            content_item = ContentItem.objects.get(pk=object_id)
            transition_content_item(
                content_item,
                ContentStatusChoices.READY_TO_DEPLOY,
            )
            return {
                "content_item_id": content_item.id,
                "status": content_item.status,
            }

        if action_key == "reject_content_item":
            from social.models import ContentItem
            from social.status_machines import transition_concept

            content_item = ContentItem.objects.get(pk=object_id)
            concept = content_item.concept
            if concept.status in ("sent", "preview_ready"):
                transition_concept(concept, "rejected", comment=note_text)
                return {
                    "content_item_id": content_item.id,
                    "concept_id": concept.id,
                    "concept_status": concept.status,
                }
            raise ValueError("Content item concept cannot be rejected in current status")

        if action_key == "request_content_revision":
            from social.constants import ContentStatusChoices
            from social.models import ContentItem
            from social.status_machines import transition_content_item

            content_item = ContentItem.objects.get(pk=object_id)
            if content_item.status == ContentStatusChoices.READY_TO_DEPLOY:
                transition_content_item(
                    content_item,
                    ContentStatusChoices.IN_PRODUCTION,
                )
            elif content_item.status in (
                ContentStatusChoices.SCHEDULED,
                ContentStatusChoices.PENDING_CLIENT_REVIEW,
            ):
                transition_content_item(
                    content_item,
                    ContentStatusChoices.IN_PRODUCTION,
                )
            return {
                "content_item_id": content_item.id,
                "status": content_item.status,
                "note": note_text,
            }

        if action_key == "approve_concept":
            from social.models import Concept
            from social.status_machines import transition_concept

            concept = Concept.objects.get(pk=object_id)
            if concept.status == "preview_ready":
                transition_concept(concept, "sent")
            if concept.status == "sent":
                transition_concept(concept, "selected", comment=note_text)
            elif concept.status != "selected":
                raise ValueError(
                    f"Concept cannot be approved from status {concept.status}",
                )
            return {"concept_id": concept.id, "status": concept.status}

        if action_key == "reject_concept":
            from social.models import Concept
            from social.status_machines import transition_concept

            concept = Concept.objects.get(pk=object_id)
            transition_concept(concept, "rejected", comment=note_text)
            return {"concept_id": concept.id, "status": concept.status}

        if action_key == "add_content_note":
            from social.models import Concept, ContentItem

            if app_label == "social" and model == "contentitem":
                content_item = ContentItem.objects.get(pk=object_id)
                concept = content_item.concept
                concept.client_comment = (
                    (concept.client_comment or "") + f"\n{note_text}"
                ).strip()
                concept.save(update_fields=["client_comment", "updated_at"])
                return {"content_item_id": content_item.id, "noted": True}
            if app_label == "social" and model == "concept":
                concept = Concept.objects.get(pk=object_id)
                concept.client_comment = (
                    (concept.client_comment or "") + f"\n{note_text}"
                ).strip()
                concept.save(update_fields=["client_comment", "updated_at"])
                return {"concept_id": concept.id, "noted": True}
            raise ValueError("add_content_note requires social content target")

        raise ValueError(f"Unsupported action_key: {action_key}")

    @classmethod
    def _update_task_status(cls, task: Task, new_status: str, note: str) -> dict:
        old = task.status
        task.status = new_status
        timestamp = timezone.now().strftime("%Y-%m-%d %H:%M:%S")
        task.description = (
            (task.description or "")
            + f"\n\n[Fireflies Context - {timestamp}] {old} → {new_status}: {note}"
        )
        if new_status == TaskStatusChoices.COMPLETED:
            task.completed_at = timezone.now()
        task.save()
        return {"task_id": task.id, "old_status": old, "new_status": new_status}

    @classmethod
    def _resolve_project(cls, injection, matched_object: dict | None) -> Project | None:
        if matched_object:
            if matched_object.get("content_type") == "project":
                return Project.objects.filter(pk=matched_object["object_id"]).first()
            if matched_object.get("content_type") == "task":
                task = Task.objects.filter(pk=matched_object["object_id"]).first()
                return task.project if task else None
        target = injection.target_object
        if isinstance(target, Project):
            return target
        if isinstance(target, Task):
            return target.project
        if isinstance(target, ClientOrder):
            return target.project
        if isinstance(target, Badge):
            parent = target.parent_object
            if isinstance(parent, Project):
                return parent
            if isinstance(parent, Task):
                return parent.project
        meta = injection.metadata or {}
        project_id = (meta.get("scope") or {}).get("project_id")
        if project_id:
            return Project.objects.filter(pk=project_id).first()
        return None

    @classmethod
    def build_library_search_text(cls, injection) -> str:
        """Build searchable text blob for Context Library retention."""
        meeting = injection.meeting
        parts = [meeting.title or "", meeting.transcript_text or ""]
        for item in injection.extracted_items or []:
            parts.append(item.get("statement") or "")
            parts.append(item.get("reference_text") or "")
        for item in injection.confirmed_items or []:
            parts.append(item.get("statement") or "")
        return "\n".join(p for p in parts if p).strip()[:50000]

    @classmethod
    def _build_note(cls, item: dict, injection) -> str:
        meeting = injection.meeting
        speaker = item.get("speaker") or "Unknown"
        ts = item.get("timestamp") or ""
        statement = item.get("statement") or ""
        link = meeting.meeting_url or f"fireflies:{meeting.fireflies_id}"
        return (
            f"[Fireflies meeting: {meeting.title or meeting.fireflies_id}] "
            f"{speaker} @ {ts}: {statement} (source: {link})"
        )

    @classmethod
    def _is_client_visible_target(cls, matched_object: dict | None) -> bool:
        if not matched_object:
            return False
        return matched_object.get("content_type") in ("task", "project", "order")

    @classmethod
    def _infer_upsell_opportunity_type(cls, item: dict) -> str:
        from project.constants import OpportunityTypeChoices

        text = " ".join(
            [
                str(item.get("statement") or ""),
                str(item.get("reference_text") or ""),
            ],
        ).lower()
        social_keywords = (
            "social",
            "instagram",
            "tiktok",
            "facebook",
            "content calendar",
            "social media",
        )
        if any(kw in text for kw in social_keywords):
            return OpportunityTypeChoices.OTHER
        if any(kw in text for kw in ("design", "creative", "branding")):
            return OpportunityTypeChoices.DESIGN
        if any(kw in text for kw in ("merch", "apparel", "product")):
            return OpportunityTypeChoices.MERCHANDISE
        return OpportunityTypeChoices.OTHER

    @classmethod
    def _strip_vendor_cost(cls, text: str) -> str:
        return VENDOR_COST_PATTERN.sub("[redacted]", text)
