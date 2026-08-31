"""
Context Library — search and list retained Fireflies context injections.

Retained injections (``retain_for_context`` in metadata) are discoverable for
Bravo background context and the Context hub Library tab.
"""

from __future__ import annotations

from django.db.models import Q

from integration.models import FirefliesContextInjection


class FirefliesContextLibraryService:
    """List and search injections kept for ongoing Bravo context."""

    @classmethod
    def list_retained(
        cls,
        *,
        limit: int = 50,
        offset: int = 0,
        client_profile_id: int | None = None,
    ) -> dict:
        qs = (
            FirefliesContextInjection.objects.filter(
                metadata__retain_for_context=True,
            )
            .select_related("meeting", "content_type")
            .order_by("-updated_at")
        )
        if client_profile_id:
            qs = qs.filter(
                metadata__scope__client_profile_id=client_profile_id,
            )

        total = qs.count()
        rows = qs[offset:offset + limit]
        return {
            "total": total,
            "offset": offset,
            "limit": limit,
            "entries": [cls._entry(row) for row in rows],
        }

    @classmethod
    def search(
        cls,
        *,
        query: str,
        limit: int = 20,
        offset: int = 0,
        client_profile_id: int | None = None,
    ) -> dict:
        normalized = (query or "").strip()
        if not normalized:
            return cls.list_retained(
                limit=limit,
                offset=offset,
                client_profile_id=client_profile_id,
            )

        qs = (
            FirefliesContextInjection.objects.filter(
                metadata__retain_for_context=True,
            )
            .select_related("meeting", "content_type")
        )

        if client_profile_id:
            qs = qs.filter(metadata__scope__client_profile_id=client_profile_id)

        text_filter = (
            Q(meeting__title__icontains=normalized)
            | Q(meeting__transcript_text__icontains=normalized)
            | Q(metadata__library_search_text__icontains=normalized)
        )
        qs = qs.filter(text_filter).order_by("-updated_at")

        total = qs.count()
        rows = qs[offset:offset + limit]
        return {
            "query": normalized,
            "total": total,
            "offset": offset,
            "limit": limit,
            "entries": [cls._entry(row, highlight=normalized) for row in rows],
        }

    @classmethod
    def set_retained(cls, injection_id: int, retained: bool) -> dict | None:
        try:
            injection = FirefliesContextInjection.objects.select_related(
                "meeting",
                "content_type",
            ).get(pk=injection_id)
        except FirefliesContextInjection.DoesNotExist:
            return None

        meta = injection.metadata or {}
        meta["retain_for_context"] = retained
        if retained:
            from ai_agents.services.fireflies_context_execution import (
                FirefliesContextExecutionService,
            )

            meta["library_search_text"] = (
                FirefliesContextExecutionService.build_library_search_text(injection)
            )
        else:
            meta.pop("library_search_text", None)
        injection.metadata = meta
        injection.save(update_fields=["metadata", "updated_at"])
        return cls._entry(injection)

    @classmethod
    def _entry(cls, injection: FirefliesContextInjection, highlight: str = "") -> dict:
        meeting = injection.meeting
        meta = injection.metadata or {}
        scope = meta.get("scope") or {}
        summary = cls._summary_snippet(injection, highlight)
        return {
            "injection_id": injection.id,
            "title": meeting.title,
            "meeting_db_id": meeting.id,
            "fireflies_id": meeting.fireflies_id,
            "meeting_date": meeting.meeting_date.isoformat()
            if meeting.meeting_date
            else None,
            "ingestion_source": meeting.ingestion_source,
            "client_profile_id": scope.get("client_profile_id"),
            "project_id": scope.get("project_id"),
            "retain_for_context": bool(meta.get("retain_for_context")),
            "summary_snippet": summary,
            "status": injection.status,
            "updated_at": injection.updated_at.isoformat(),
        }

    @classmethod
    def _summary_snippet(
        cls,
        injection: FirefliesContextInjection,
        highlight: str = "",
        max_len: int = 240,
    ) -> str:
        meta = injection.metadata or {}
        library_text = (meta.get("library_search_text") or "").strip()
        if library_text:
            text = library_text
        else:
            parts = []
            for item in (injection.confirmed_items or injection.extracted_items or [])[:5]:
                stmt = item.get("statement")
                if stmt:
                    parts.append(str(stmt))
            text = " ".join(parts) or (injection.meeting.transcript_text or "")[:max_len]

        if highlight and highlight.lower() in text.lower():
            idx = text.lower().index(highlight.lower())
            start = max(0, idx - 60)
            end = min(len(text), idx + len(highlight) + 60)
            text = text[start:end].strip()

        if len(text) > max_len:
            return text[: max_len - 3].rstrip() + "..."
        return text
