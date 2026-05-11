"""
ORM reporting tools — operations domain.

User identity is read from the acting-user contextvar set by the orchestrator
engine before each tool call. Tools never ask the LLM for user_id or role.
"""
import logging
from typing import Any, Type

from asgiref.sync import sync_to_async
from django.db.models import Sum, Count, Avg, F, Q, ExpressionWrapper, DurationField
from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from ai_agents.tools._scope import get_acting_user
from ..pipeline.period_utils import parse_period

logger = logging.getLogger(__name__)

# Roles that see ALL data unscoped (no created_by/user filter applied)
_ADMIN_ROLES = {"super_admin", "admin", "owner", "manager_project"}


def _get_user_context() -> tuple[int | None, str]:
    """Return (user_id, user_role) from the acting-user contextvar."""
    user = get_acting_user()
    if user is None:
        return None, "ADMIN"  # unscoped fallback (e.g. pipeline direct call)
    return user.id, str(getattr(user, "role", "ADMIN"))


# ── Input schemas — period only, no user_id/role exposed to LLM ──────────────

class PeriodInput(BaseModel):
    period: str = Field(
        default="this month",
        description="Time period to report on. Examples: 'this month', 'last quarter', 'this year', 'last 30 days'. Defaults to this month.",
    )


class EmptyInput(BaseModel):
    pass


# ── Tools ─────────────────────────────────────────────────────────────────────

class GetTaskThroughputTool(BaseTool):
    name: str = "get_task_throughput"
    description: str = (
        "Returns count of completed tasks grouped by assignee and project for a period. "
        "Use for staff productivity reports, team output analysis, and workload tracking."
    )
    args_schema: Type[BaseModel] = PeriodInput

    def _run(self, period: str = "this month") -> dict[str, Any]:
        from project.models import Task
        user_id, user_role = _get_user_context()
        start, end = parse_period(period)
        qs = Task.objects.filter(
            status="completed",
            completed_at__date__range=(start, end),
        )
        if user_role not in _ADMIN_ROLES and user_id is not None:
            qs = qs.filter(Q(created_by_id=user_id) | Q(assignee_id=user_id))

        rows = (
            qs
            .values(
                assignee_email=F("assignee__email"),
                project_name=F("project__name"),
            )
            .annotate(tasks_completed=Count("id"))
            .order_by("-tasks_completed")[:50]
        )
        return {"period": f"{start} to {end}", "rows": list(rows)}

    async def _arun(self, period: str = "this month") -> dict[str, Any]:
        return await sync_to_async(self._run)(period)


class GetTimeLoggedTool(BaseTool):
    name: str = "get_time_logged"
    description: str = (
        "Returns total hours logged per user (via TimeTracker) in a period. "
        "Use for billable hours reports, utilisation analysis, and staff time tracking."
    )
    args_schema: Type[BaseModel] = PeriodInput

    def _run(self, period: str = "this month") -> dict[str, Any]:
        from project.models import TimeTracker
        user_id, user_role = _get_user_context()
        start, end = parse_period(period)
        qs = TimeTracker.objects.filter(
            date__range=(start, end),
            total_duration__isnull=False,
        )
        if user_role not in _ADMIN_ROLES and user_id is not None:
            qs = qs.filter(user_id=user_id)

        rows = (
            qs
            .values(user_email=F("user__email"))
            .annotate(total_duration_sum=Sum("total_duration"))
            .order_by("-total_duration_sum")[:50]
        )

        result = []
        for r in rows:
            td = r["total_duration_sum"]
            hours = round(td.total_seconds() / 3600, 2) if td else 0
            result.append({"user": r["user_email"], "hours_logged": hours})

        return {"period": f"{start} to {end}", "rows": result}

    async def _arun(self, period: str = "this month") -> dict[str, Any]:
        return await sync_to_async(self._run)(period)


class GetVendorLeadTimesTool(BaseTool):
    name: str = "get_vendor_lead_times"
    description: str = (
        "Returns average purchase order lead time (days from placed to delivered) per vendor. "
        "Use for supply chain analysis, vendor performance evaluation, and delivery benchmarking."
    )
    args_schema: Type[BaseModel] = EmptyInput

    def _run(self) -> dict[str, Any]:
        from purchase_order.models import Order as PurchaseOrder
        user_id, user_role = _get_user_context()
        qs = PurchaseOrder.objects.filter(delivered_at__isnull=False)
        if user_role not in _ADMIN_ROLES and user_id is not None:
            qs = qs.filter(created_by_id=user_id)

        rows = (
            qs
            .values(vendor_name=F("vendor__name"))
            .annotate(
                avg_lead_days=Avg(
                    ExpressionWrapper(
                        F("delivered_at") - F("placed_at"),
                        output_field=DurationField(),
                    )
                ),
                order_count=Count("id"),
            )
            .order_by("avg_lead_days")[:30]
        )

        result = []
        for r in rows:
            td = r["avg_lead_days"]
            avg_days = round(td.total_seconds() / 86400, 1) if td else None
            result.append({
                "vendor": r["vendor_name"],
                "avg_lead_days": avg_days,
                "order_count": r["order_count"],
            })

        return {"rows": result}

    async def _arun(self) -> dict[str, Any]:
        return await sync_to_async(self._run)()


class GetVendorSpendTool(BaseTool):
    name: str = "get_vendor_spend"
    description: str = (
        "Returns total purchase order spend per vendor in a given period. "
        "Use for procurement spend analysis, cost tracking, and vendor cost comparison."
    )
    args_schema: Type[BaseModel] = PeriodInput

    def _run(self, period: str = "this month") -> dict[str, Any]:
        from purchase_order.models import Order as PurchaseOrder
        user_id, user_role = _get_user_context()
        start, end = parse_period(period)
        qs = PurchaseOrder.objects.filter(placed_at__date__range=(start, end))
        if user_role not in _ADMIN_ROLES and user_id is not None:
            qs = qs.filter(created_by_id=user_id)

        rows = (
            qs
            .values(vendor_name=F("vendor__name"))
            .annotate(
                total_spend=Sum("items__amount"),  # sum line item amounts
                order_count=Count("id", distinct=True),
            )
            .order_by("-total_spend")[:30]
        )
        return {"period": f"{start} to {end}", "rows": list(rows)}

    async def _arun(self, period: str = "this month") -> dict[str, Any]:
        return await sync_to_async(self._run)(period)


class GetClientCOHistoryTool(BaseTool):
    name: str = "get_client_co_history"
    description: str = (
        "Returns client order history with status counts (delivered, in progress, cancelled) "
        "grouped by client. Use for client relationship reports and order fulfilment analysis."
    )
    args_schema: Type[BaseModel] = PeriodInput

    def _run(self, period: str = "this month") -> dict[str, Any]:
        from client.models import Order as ClientOrder
        user_id, user_role = _get_user_context()
        start, end = parse_period(period)
        qs = ClientOrder.objects.filter(created_at__date__range=(start, end))
        if user_role not in _ADMIN_ROLES and user_id is not None:
            qs = qs.filter(Q(created_by_id=user_id) | Q(user_id=user_id))

        rows = (
            qs
            .values(client_email=F("client__email"), order_status=F("status"))
            .annotate(order_count=Count("id"))
            .order_by("client_email", "order_status")
        )

        pivot: dict[str, dict] = {}
        for r in rows:
            c = r["client_email"] or "unknown"
            if c not in pivot:
                pivot[c] = {"client": c, "total": 0}
            pivot[c][r["order_status"]] = r["order_count"]
            pivot[c]["total"] += r["order_count"]

        return {
            "period": f"{start} to {end}",
            "rows": sorted(pivot.values(), key=lambda x: -x["total"])[:50],
        }

    async def _arun(self, period: str = "this month") -> dict[str, Any]:
        return await sync_to_async(self._run)(period)
