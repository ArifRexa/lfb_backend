"""
Data Hygiene Tools for AI Agents.

Provides tools for:
- Duplicate detection (clients, contacts, products, vendors)
- Missing data audit
- Stale record review
"""

from typing import Any, Dict, Optional, Type
from pydantic import BaseModel, Field
from langchain_core.tools import BaseTool
from asgiref.sync import sync_to_async
from django.db.models import Q, Count


# =============================================================================
# DETECT DUPLICATES
# =============================================================================


class DetectDuplicatesInput(BaseModel):
    entity_type: str = Field(
        description="Entity type to check: clients, products, vendors"
    )
    threshold: int = Field(default=3, description="Minimum name similarity length for matching")


class DetectDuplicatesTool(BaseTool):
    """Detect potential duplicate records. Read-only."""

    name: str = "detect_duplicates"
    description: str = """
    Detect potential duplicate records by finding entries with similar names.
    Supports: clients, products, vendors.
    Returns groups of potential duplicates.
    Read-only.
    """
    args_schema: Type[BaseModel] = DetectDuplicatesInput

    def _run(self, entity_type: str, threshold: int = 3) -> Dict[str, Any]:
        return self._detect_sync(entity_type, threshold)

    async def _arun(self, entity_type: str, threshold: int = 3) -> Dict[str, Any]:
        return await sync_to_async(self._detect_sync)(entity_type, threshold)

    def _detect_sync(self, entity_type: str, threshold: int) -> Dict[str, Any]:
        if entity_type == "clients":
            return self._detect_client_duplicates()
        elif entity_type == "products":
            return self._detect_product_duplicates()
        elif entity_type == "vendors":
            return self._detect_vendor_duplicates()
        else:
            return {"error": f"Unknown entity type: {entity_type}. Supported: clients, products, vendors"}

    def _detect_client_duplicates(self) -> Dict[str, Any]:
        from user.models import User
        from user.constants import UserRoleChoices

        clients = User.objects.filter(
            role=UserRoleChoices.CLIENT, is_active=True
        ).values("id", "name", "email").order_by("name")

        # Group by similar names (case-insensitive)
        name_groups = {}
        for c in clients:
            key = c["name"].strip().lower()
            name_groups.setdefault(key, []).append(c)

        duplicates = [
            {"name": group[0]["name"], "records": group}
            for group in name_groups.values()
            if len(group) > 1
        ]

        return {
            "entity_type": "clients",
            "total_checked": clients.count(),
            "duplicate_groups": len(duplicates),
            "duplicates": duplicates[:20],
        }

    def _detect_product_duplicates(self) -> Dict[str, Any]:
        from inventory.models import Product

        products = Product.objects.filter(
            parent__isnull=True, is_active=True
        ).values("id", "name", "sku").order_by("name")

        name_groups = {}
        for p in products:
            key = p["name"].strip().lower()
            name_groups.setdefault(key, []).append(p)

        duplicates = [
            {"name": group[0]["name"], "records": group}
            for group in name_groups.values()
            if len(group) > 1
        ]

        return {
            "entity_type": "products",
            "total_checked": products.count(),
            "duplicate_groups": len(duplicates),
            "duplicates": duplicates[:20],
        }

    def _detect_vendor_duplicates(self) -> Dict[str, Any]:
        from purchase_order.models.vendor import Vendor

        vendors = Vendor.objects.filter(is_active=True).values("id", "name", "email").order_by("name")

        name_groups = {}
        for v in vendors:
            key = v["name"].strip().lower()
            name_groups.setdefault(key, []).append(v)

        duplicates = [
            {"name": group[0]["name"], "records": group}
            for group in name_groups.values()
            if len(group) > 1
        ]

        return {
            "entity_type": "vendors",
            "total_checked": vendors.count(),
            "duplicate_groups": len(duplicates),
            "duplicates": duplicates[:20],
        }


# =============================================================================
# MISSING DATA AUDIT
# =============================================================================


class MissingDataAuditInput(BaseModel):
    entity_type: str = Field(
        description="Entity type to audit: tasks, projects, clients, products"
    )
    limit: int = Field(default=20, description="Max results per category")


class MissingDataAuditTool(BaseTool):
    """Find records with missing important data. Read-only."""

    name: str = "missing_data_audit"
    description: str = """
    Audit records for missing important data.
    Supports: tasks (no due date, no owner), projects (no owner, no client),
    clients (no primary contact), products (no vendor).
    Read-only.
    """
    args_schema: Type[BaseModel] = MissingDataAuditInput

    def _run(self, entity_type: str, limit: int = 20) -> Dict[str, Any]:
        return self._audit_sync(entity_type, min(limit, 50))

    async def _arun(self, entity_type: str, limit: int = 20) -> Dict[str, Any]:
        return await sync_to_async(self._audit_sync)(entity_type, min(limit, 50))

    def _audit_sync(self, entity_type: str, limit: int) -> Dict[str, Any]:
        if entity_type == "tasks":
            return self._audit_tasks(limit)
        elif entity_type == "projects":
            return self._audit_projects(limit)
        elif entity_type == "clients":
            return self._audit_clients(limit)
        elif entity_type == "products":
            return self._audit_products(limit)
        else:
            return {"error": f"Unknown entity type: {entity_type}. Supported: tasks, projects, clients, products"}

    def _audit_tasks(self, limit: int) -> Dict[str, Any]:
        from project.models import Task
        from project.constants import TaskStatusChoices

        active = Task.objects.exclude(
            status__in=[TaskStatusChoices.COMPLETED, TaskStatusChoices.CANCELLED, TaskStatusChoices.ARCHIVED]
        )

        no_due_date = active.filter(due_date__isnull=True)
        no_assignee = active.filter(assignee__isnull=True)
        no_project = active.filter(project__isnull=True)

        return {
            "entity_type": "tasks",
            "issues": {
                "no_due_date": {
                    "count": no_due_date.count(),
                    "items": [{"id": t.id, "name": t.name} for t in no_due_date[:limit]],
                },
                "no_assignee": {
                    "count": no_assignee.count(),
                    "items": [{"id": t.id, "name": t.name} for t in no_assignee[:limit]],
                },
                "no_project": {
                    "count": no_project.count(),
                    "items": [{"id": t.id, "name": t.name} for t in no_project[:limit]],
                },
            },
        }

    def _audit_projects(self, limit: int) -> Dict[str, Any]:
        from project.models import Project
        from project.constants import ProjectStatusChoices

        active = Project.objects.exclude(
            status__in=[ProjectStatusChoices.COMPLETED, ProjectStatusChoices.CANCELLED, ProjectStatusChoices.ARCHIVED]
        )

        no_client = active.filter(client__isnull=True)
        no_assignee = active.annotate(_assignee_count=Count("assignees")).filter(
            _assignee_count=0
        )
        no_due_date = active.filter(
            desired_due_date__isnull=True, est_end_date__isnull=True
        )

        return {
            "entity_type": "projects",
            "issues": {
                "no_client": {
                    "count": no_client.count(),
                    "items": [{"id": p.id, "name": p.name, "code": p.code} for p in no_client[:limit]],
                },
                "no_assignee": {
                    "count": no_assignee.count(),
                    "items": [{"id": p.id, "name": p.name, "code": p.code} for p in no_assignee[:limit]],
                },
                "no_due_date": {
                    "count": no_due_date.count(),
                    "items": [{"id": p.id, "name": p.name, "code": p.code} for p in no_due_date[:limit]],
                },
            },
        }

    def _audit_clients(self, limit: int) -> Dict[str, Any]:
        from user.models import User
        from user.constants import UserRoleChoices

        clients = User.objects.filter(role=UserRoleChoices.CLIENT, is_active=True)

        no_email = clients.filter(Q(email="") | Q(email__isnull=True))
        no_phone = clients.filter(Q(phone_number="") | Q(phone_number__isnull=True))

        return {
            "entity_type": "clients",
            "issues": {
                "no_email": {
                    "count": no_email.count(),
                    "items": [{"id": c.id, "name": c.name} for c in no_email[:limit]],
                },
                "no_phone": {
                    "count": no_phone.count(),
                    "items": [{"id": c.id, "name": c.name} for c in no_phone[:limit]],
                },
            },
        }

    def _audit_products(self, limit: int) -> Dict[str, Any]:
        from inventory.models import Product

        products = Product.objects.filter(parent__isnull=True, is_active=True)

        no_sku = products.filter(Q(sku="") | Q(sku__isnull=True))
        no_price = products.filter(Q(unit_price__isnull=True) | Q(unit_price=0))

        return {
            "entity_type": "products",
            "issues": {
                "no_sku": {
                    "count": no_sku.count(),
                    "items": [{"id": p.id, "name": p.name} for p in no_sku[:limit]],
                },
                "no_price": {
                    "count": no_price.count(),
                    "items": [{"id": p.id, "name": p.name} for p in no_price[:limit]],
                },
            },
        }


# =============================================================================
# STALE RECORD REVIEW
# =============================================================================


class StaleRecordReviewInput(BaseModel):
    entity_type: str = Field(
        description="Entity type to review: projects, opportunities, proposals, purchase_orders"
    )
    days_inactive: int = Field(default=30, description="Days without activity to consider stale")
    limit: int = Field(default=20, description="Max results")


class StaleRecordReviewTool(BaseTool):
    """Find stale records with no recent activity. Read-only."""

    name: str = "stale_record_review"
    description: str = """
    Find stale records — projects, opportunities, proposals, or POs
    that haven't been updated in a specified number of days.
    Read-only.
    """
    args_schema: Type[BaseModel] = StaleRecordReviewInput

    def _run(self, entity_type: str, days_inactive: int = 30, limit: int = 20) -> Dict[str, Any]:
        return self._review_sync(entity_type, days_inactive, min(limit, 50))

    async def _arun(self, entity_type: str, days_inactive: int = 30, limit: int = 20) -> Dict[str, Any]:
        return await sync_to_async(self._review_sync)(entity_type, days_inactive, min(limit, 50))

    def _review_sync(self, entity_type: str, days_inactive: int, limit: int) -> Dict[str, Any]:
        from django.utils import timezone
        from datetime import timedelta

        cutoff = timezone.now() - timedelta(days=days_inactive)

        if entity_type == "projects":
            return self._stale_projects(cutoff, limit)
        elif entity_type == "opportunities":
            return self._stale_opportunities(cutoff, limit)
        elif entity_type == "proposals":
            return self._stale_proposals(cutoff, limit)
        elif entity_type == "purchase_orders":
            return self._stale_pos(cutoff, limit)
        else:
            return {"error": f"Unknown entity type: {entity_type}. Supported: projects, opportunities, proposals, purchase_orders"}

    def _stale_projects(self, cutoff, limit: int) -> Dict[str, Any]:
        from project.models import Project
        from project.constants import ProjectStatusChoices

        stale = Project.objects.filter(
            updated_at__lt=cutoff
        ).exclude(
            status__in=[ProjectStatusChoices.COMPLETED, ProjectStatusChoices.CANCELLED, ProjectStatusChoices.ARCHIVED]
        ).select_related("client").order_by("updated_at")

        return {
            "entity_type": "projects",
            "total_stale": stale.count(),
            "items": [{
                "id": p.id, "name": p.name, "code": p.code,
                "client": p.client.name if p.client else None,
                "status": p.status,
                "last_updated": str(p.updated_at),
            } for p in stale[:limit]],
        }

    def _stale_opportunities(self, cutoff, limit: int) -> Dict[str, Any]:
        from project.models import Opportunity

        stale = Opportunity.objects.filter(
            updated_at__lt=cutoff
        ).exclude(
            status__in=["converted", "lost", "archived"]
        ).select_related("client").order_by("updated_at")

        return {
            "entity_type": "opportunities",
            "total_stale": stale.count(),
            "items": [{
                "id": o.id, "title": o.title,
                "client": o.client.name if o.client else None,
                "status": o.status,
                "last_updated": str(o.updated_at),
            } for o in stale[:limit]],
        }

    def _stale_proposals(self, cutoff, limit: int) -> Dict[str, Any]:
        from project.models import ProjectProposal

        stale = ProjectProposal.objects.filter(
            updated_at__lt=cutoff
        ).exclude(
            status__in=["approved", "rejected"]
        ).select_related("project__client").order_by("updated_at")

        return {
            "entity_type": "proposals",
            "total_stale": stale.count(),
            "items": [{
                "id": p.id,
                "project": p.project.name if p.project else None,
                "status": p.status,
                "last_updated": str(p.updated_at),
            } for p in stale[:limit]],
        }

    def _stale_pos(self, cutoff, limit: int) -> Dict[str, Any]:
        from purchase_order.models import Order

        stale = Order.objects.filter(
            updated_at__lt=cutoff
        ).exclude(
            status__in=["delivered", "returned"]
        ).select_related("vendor").order_by("updated_at")

        return {
            "entity_type": "purchase_orders",
            "total_stale": stale.count(),
            "items": [{
                "id": o.id, "code": o.code,
                "vendor": o.vendor.name if o.vendor else None,
                "status": o.status,
                "last_updated": str(o.updated_at),
            } for o in stale[:limit]],
        }
