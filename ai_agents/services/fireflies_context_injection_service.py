"""
Injection list/detail, scope updates, and grouped response builders for Fireflies context APIs.
"""

from __future__ import annotations

from django.db.models import Count

from ai_agents.services.fireflies_context_item_order import (
    sort_extracted_items_newest_first,
)
from integration.models import (
    FirefliesContextInjection,
    FirefliesContextInjectionStatus,
    FirefliesMeeting,
)


class FirefliesContextInjectionService:
    """Read and update injection records for API responses."""

    GROUP_LABELS = {
        "current_target": "This object",
        "sibling": "Somewhere else",
        "unmatched": "No match",
    }

    @classmethod
    def list_injections(
        cls,
        *,
        status: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict:
        qs = FirefliesContextInjection.objects.select_related(
            "meeting",
            "content_type",
            "initiated_by",
        ).order_by("-updated_at")

        if status:
            qs = qs.filter(status=status)

        total = qs.count()
        rows = qs[offset:offset + limit]

        summaries = []
        for inj in rows:
            summaries.append(cls._summary(inj))

        status_counts = {
            row["status"]: row["count"]
            for row in FirefliesContextInjection.objects.values("status").annotate(
                count=Count("id"),
            )
        }

        return {
            "total": total,
            "offset": offset,
            "limit": limit,
            "status_counts": status_counts,
            "injections": summaries,
        }

    @classmethod
    def get_detail(cls, injection_id: int) -> dict | None:
        try:
            injection = FirefliesContextInjection.objects.select_related(
                "meeting",
                "content_type",
                "initiated_by",
                "confirmed_by",
            ).get(pk=injection_id)
        except FirefliesContextInjection.DoesNotExist:
            return None
        return cls._detail(injection)

    @classmethod
    def update_scope(cls, injection_id: int, scope_data: dict) -> dict:
        injection = FirefliesContextInjection.objects.select_related("meeting").get(
            pk=injection_id,
        )
        meta = injection.metadata or {}
        scope = dict(meta.get("scope") or {})
        for key in ("client_profile_id", "project_id", "attendee_names"):
            if key in scope_data:
                scope[key] = scope_data[key]
        meta["scope"] = scope
        injection.metadata = meta

        meeting = injection.meeting
        if scope.get("attendee_names"):
            participants = []
            for name in scope["attendee_names"]:
                participants.append({"name": name, "email": ""})
            meeting.participants = participants
            meeting.save(update_fields=["participants", "updated_at"])

        injection.save(update_fields=["metadata", "updated_at"])
        return cls._detail(injection)

    @classmethod
    def _summary(cls, injection: FirefliesContextInjection) -> dict:
        meeting = injection.meeting
        items = injection.extracted_items or []
        pending_items = sum(
            1 for i in items if not any(
                c.get("item_id") == i.get("item_id") and c.get("applied_at")
                for c in (injection.confirmed_items or [])
            )
        )
        return {
            "injection_id": injection.id,
            "status": injection.status,
            "meeting_db_id": meeting.id,
            "fireflies_id": meeting.fireflies_id,
            "title": meeting.title,
            "meeting_date": meeting.meeting_date.isoformat() if meeting.meeting_date else None,
            "target": {
                "app_label": injection.content_type.app_label,
                "content_type": injection.content_type.model,
                "object_id": injection.object_id,
            },
            "item_count": len(items),
            "pending_item_count": pending_items,
            "initiation_source": injection.initiation_source,
            "processing_error": (injection.metadata or {}).get("processing_error"),
            "updated_at": injection.updated_at.isoformat(),
        }

    @classmethod
    def _detail(cls, injection: FirefliesContextInjection) -> dict:
        meeting = injection.meeting
        meta = injection.metadata or {}
        scope = meta.get("scope") or {}
        grouped = cls._group_items(injection)

        return {
            "injection_id": injection.id,
            "status": injection.status,
            "processing_error": meta.get("processing_error"),
            "retain_for_context": bool(meta.get("retain_for_context")),
            "meeting": {
                "meeting_db_id": meeting.id,
                "fireflies_id": meeting.fireflies_id,
                "title": meeting.title,
                "meeting_date": meeting.meeting_date.isoformat()
                if meeting.meeting_date
                else None,
                "meeting_url": meeting.meeting_url,
                "duration_minutes": meeting.duration_minutes,
                "participants": meeting.participants or [],
                "ingestion_source": meeting.ingestion_source,
            },
            "target": {
                "app_label": injection.content_type.app_label,
                "content_type": injection.content_type.model,
                "object_id": injection.object_id,
            },
            "scope": {
                "client_profile_id": scope.get("client_profile_id"),
                "project_id": scope.get("project_id"),
                "attendee_names": scope.get("attendee_names") or [],
                "needs_scope": cls._needs_scope(meeting, scope),
            },
            "initiation_source": injection.initiation_source,
            "initiated_by_id": injection.initiated_by_id,
            "grouped_items": grouped,
            "client_groups": cls._client_groups(injection),
            "confirmed_items": injection.confirmed_items or [],
            "confirmed_at": injection.confirmed_at.isoformat()
            if injection.confirmed_at
            else None,
            "summary": cls._apply_summary(injection),
        }

    @classmethod
    def _needs_scope(cls, meeting: FirefliesMeeting, scope: dict) -> bool:
        if meeting.ingestion_source != "markdown_upload":
            return False
        has_attendees = bool(scope.get("attendee_names")) or bool(meeting.participants)
        has_client = bool(scope.get("client_profile_id")) or bool(scope.get("project_id"))
        return not (has_attendees and has_client)

    @classmethod
    def _group_items(cls, injection: FirefliesContextInjection) -> list[dict]:
        items = injection.extracted_items or []
        buckets: dict[str, list] = {
            "current_target": [],
            "sibling": [],
            "unmatched": [],
        }
        for item in items:
            group = item.get("routing_group") or "unmatched"
            if group not in buckets:
                group = "unmatched"
            buckets[group].append(item)

        result = []
        for key in ("current_target", "sibling", "unmatched"):
            if not buckets[key]:
                continue
            bucket_items = sort_extracted_items_newest_first(buckets[key])
            label = cls.GROUP_LABELS[key]
            header = label
            if key == "sibling" and bucket_items:
                first = bucket_items[0].get("matched_object")
                if first:
                    header = first.get("display_name") or label
            result.append(
                {
                    "routing_group": key,
                    "header": header,
                    "items": bucket_items,
                },
            )
        return result

    @classmethod
    def _client_groups(cls, injection: FirefliesContextInjection) -> list[dict]:
        """Group items by client for multi-client meetings (spec §6.2)."""
        items = injection.extracted_items or []
        by_client: dict[str, list] = {}
        labels: dict[str, str] = {}
        profile_ids: dict[str, int | None] = {}

        for item in items:
            scope = item.get("client_scope") or {}
            key = str(scope.get("client_profile_id") or scope.get("client_label") or "unknown")
            by_client.setdefault(key, []).append(item)
            labels[key] = scope.get("client_label") or "Unknown client"
            profile_ids[key] = scope.get("client_profile_id")

        if len(by_client) <= 1:
            return []

        groups = []
        for key, client_items in by_client.items():
            buckets: dict[str, list] = {
                "current_target": [],
                "sibling": [],
                "unmatched": [],
            }
            for item in client_items:
                group = item.get("routing_group") or "unmatched"
                if group not in buckets:
                    group = "unmatched"
                buckets[group].append(item)

            grouped_items = []
            for routing_key in ("current_target", "sibling", "unmatched"):
                if not buckets[routing_key]:
                    continue
                bucket_items = sort_extracted_items_newest_first(buckets[routing_key])
                label = cls.GROUP_LABELS[routing_key]
                header = label
                if routing_key == "sibling" and bucket_items:
                    first = bucket_items[0].get("matched_object")
                    if first:
                        header = first.get("display_name") or label
                grouped_items.append(
                    {
                        "routing_group": routing_key,
                        "header": header,
                        "items": bucket_items,
                    },
                )

            groups.append(
                {
                    "client_profile_id": profile_ids.get(key),
                    "client_label": labels.get(key) or "Unknown client",
                    "item_count": len(client_items),
                    "grouped_items": grouped_items,
                },
            )

        groups.sort(key=lambda g: g["client_label"])
        return groups

    @classmethod
    def _apply_summary(cls, injection: FirefliesContextInjection) -> dict:
        items = injection.extracted_items or []
        confirmed = injection.confirmed_items or []
        applied = [c for c in confirmed if c.get("applied_at") and c.get("action_key") != "skip"]
        skipped = [c for c in confirmed if c.get("action_key") == "skip" or c.get("result", {}).get("skipped")]
        return {
            "total_items": len(items),
            "to_apply": len(items) - len(confirmed),
            "applied_count": len(applied),
            "skipped_count": len(skipped),
        }
