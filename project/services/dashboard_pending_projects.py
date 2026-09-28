"""
Pending projects for the owner/CEO dashboard "Awaiting approvals" widget.

Mirrors GET /api/v1/project/projects/?status=pending&ordering=-updated_at
with AudienceFilter scoping via scope_queryset_for_client_company.
"""

from __future__ import annotations

from typing import Any, Optional

from app.utils.filters import scope_queryset_for_client_company
from project.constants import ProjectStatusChoices
from project.models import Project

DEFAULT_LIST_LIMIT = 20


def _client_display_name(client) -> Optional[str]:
    if not client:
        return None
    for attr in ("name", "full_name", "company"):
        value = getattr(client, attr, None)
        if value and str(value).strip():
            return str(value).strip()
    return None


def pending_projects_queryset_for_user(user):
    """Queryset of pending projects visible to user (dashboard widget parity)."""
    qs = Project.objects.select_related(
        "client",
        "delivery_method",
        "work_type",
    )
    qs = scope_queryset_for_client_company(qs, user, client_path="client")
    return qs.filter(status=ProjectStatusChoices.PENDING).order_by("-updated_at")


def pending_projects_for_dashboard(
    user,
    *,
    limit: int = DEFAULT_LIST_LIMIT,
) -> dict[str, Any]:
    """Count + first page of pending projects (same filters as the dashboard widget)."""
    if not user:
        return {"count": 0, "items": []}

    qs = pending_projects_queryset_for_user(user)
    count = qs.count()
    items = []
    for project in qs[:limit]:
        items.append(
            {
                "id": project.id,
                "code": project.code,
                "name": project.name,
                "client_name": _client_display_name(project.client),
                "updated_at": (
                    project.updated_at.isoformat() if project.updated_at else None
                ),
            }
        )
    return {"count": count, "items": items}
