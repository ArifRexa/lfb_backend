"""
ORM reporting tools — operations domain.

User identity is read from the acting-user contextvar set by the orchestrator
engine before each tool call. Tools never ask the LLM for user_id or role.
"""
import logging
from typing import Any, Type

from asgiref.sync import sync_to_async
from django.db.models import Sum, Count, Avg, F, Q, ExpressionWrapper, DurationField, Value, Subquery, IntegerField, Min, Max, OuterRef
from django.db.models.functions import Extract, Round, Coalesce
from django.db.models import FloatField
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
        description="Time period to report on. Examples: 'this month', 'last week', 'this week', 'last quarter', 'this year', 'last 30 days'. Defaults to this month.",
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


class BillableTaskReportInput(BaseModel):
    project: str | None = Field(default=None, description="Comma-separated project IDs to filter by. Example: '1,2,3'")
    status: str | None = Field(default=None, description="Comma-separated task statuses to filter by. Example: 'pending,in_progress,completed'")
    client: int | None = Field(default=None, description="Client ID to filter by")
    assignee_name: str | None = Field(default=None, description="Assignee name to filter by (partial match)")
    assigned_by_name: str | None = Field(default=None, description="Assigned by name to filter by (partial match)")
    created_at_after: str | None = Field(default=None, description="Created at start date (YYYY-MM-DD)")
    created_at_before: str | None = Field(default=None, description="Created at end date (YYYY-MM-DD)")
    updated_at_after: str | None = Field(default=None, description="Updated at start date (YYYY-MM-DD)")
    updated_at_before: str | None = Field(default=None, description="Updated at end date (YYYY-MM-DD)")
    due_at_after: str | None = Field(default=None, description="Due at start date (YYYY-MM-DD)")
    due_at_before: str | None = Field(default=None, description="Due at end date (YYYY-MM-DD)")
    is_timer_billable: bool | None = Field(default=None, description="Whether task timer is billable (true/false)")
    cumulative_hours_min: float | None = Field(default=None, description="Minimum cumulative hours")
    cumulative_hours_max: float | None = Field(default=None, description="Maximum cumulative hours")
    timer_date_after: str | None = Field(default=None, description="Timer date range start (YYYY-MM-DD)")
    timer_date_before: str | None = Field(default=None, description="Timer date range end (YYYY-MM-DD)")
    search: str | None = Field(default=None, description="Search by task name or ID (partial match)")
    period: str | None = Field(default=None, description="Time period shortcut (e.g. 'this month', 'last week'). Overrides created_at filters if provided.")
    limit: int | None = Field(default=500, description="Maximum number of rows to return. Default 500. Use higher values to see more results.")


class GetBillableTasksReportTool(BaseTool):
    name: str = "get_billable_tasks_report"
    description: str = (
        "Returns billable task report with tracked hours, timer dates, and task details. "
        "Use for billing reports, task time analysis, and team productivity tracking. "
        "Supports filtering by project, status, client, assignee, dates, hours, and more."
    )
    args_schema: Type[BaseModel] = BillableTaskReportInput

    def _run(
        self,
        project: str | None = None,
        status: str | None = None,
        client: int | None = None,
        assignee_name: str | None = None,
        assigned_by_name: str | None = None,
        created_at_after: str | None = None,
        created_at_before: str | None = None,
        updated_at_after: str | None = None,
        updated_at_before: str | None = None,
        due_at_after: str | None = None,
        due_at_before: str | None = None,
        is_timer_billable: bool | None = None,
        cumulative_hours_min: float | None = None,
        cumulative_hours_max: float | None = None,
        timer_date_after: str | None = None,
        timer_date_before: str | None = None,
        search: str | None = None,
        period: str | None = None,
        limit: int | None = 500,
    ) -> dict[str, Any]:
        from django.db.models import Q, F, Value, Subquery, IntegerField, OuterRef
        from django.db.models.functions import Extract, Round, Coalesce
        from django.db.models import FloatField
        from django_filters.rest_framework import DjangoFilterBackend
        from rest_framework.filters import OrderingFilter
        from project.models import Task, TimeTracker
        from project.filters import BillableTaskReportFilterSet
        from project.views.task import TaskReportMixin

        user_id, user_role = _get_user_context()

        time_trackers = TaskReportMixin._billable_task_time_tracker_filter()
        cumulative_duration_subq = TaskReportMixin._billable_task_cumulative_duration_subquery()
        qs = (
            Task.objects.filter(
                parent__isnull=True,
                parent_version__isnull=True,
            )
            .annotate(
                cumulative_hours=Round(
                    Coalesce(
                        ExpressionWrapper(
                            Extract(
                                Subquery(cumulative_duration_subq),
                                "epoch",
                            )
                            / Value(3600.0),
                            output_field=FloatField(),
                        ),
                        0.0,
                    ),
                    2,
                ),
                min_timer_date=Subquery(
                    time_trackers.order_by("date").values("date")[:1]
                ),
                max_timer_date=Subquery(
                    time_trackers.order_by("-date").values("date")[:1]
                ),
                project_name=F("project__name"),
                assignee_name=F("assignee__name"),
                assigned_by_name=F("assigned_by__name"),
                invoice_id=F("invoice_task_line__invoice_id"),
                client_name=F("project__client__name"),
            )
            .values(
                "id",
                "name",
                "is_timer_billable",
                "cumulative_hours",
                "min_timer_date",
                "max_timer_date",
                "created_at",
                "updated_at",
                "status",
                "invoice_id",
                "project_name",
                "assignee_name",
                "assigned_by_name",
                "project_id",
                "client_name",
                "due_at",
            )
        )

        qs = qs.filter(is_billable=True)

        if period:
            p_start, p_end = parse_period(period)
            qs = qs.filter(created_at__date__range=(p_start, p_end))
        else:
            if created_at_after:
                qs = qs.filter(created_at__date__gte=created_at_after)
            if created_at_before:
                qs = qs.filter(created_at__date__lte=created_at_before)

        if updated_at_after:
            qs = qs.filter(updated_at__date__gte=updated_at_after)
        if updated_at_before:
            qs = qs.filter(updated_at__date__lte=updated_at_before)

        if due_at_after:
            qs = qs.filter(due_at__date__gte=due_at_after)
        if due_at_before:
            qs = qs.filter(due_at__date__lte=due_at_before)

        if project:
            project_ids = [p.strip() for p in project.split(",") if p.strip().isdigit()]
            if project_ids:
                qs = qs.filter(project_id__in=project_ids)

        if status:
            status_list = [s.strip() for s in status.split(",") if s.strip()]
            if status_list:
                qs = qs.filter(status__in=status_list)

        if client:
            qs = qs.filter(project__client_id=client)

        if is_timer_billable is not None:
            qs = qs.filter(is_timer_billable=is_timer_billable)

        if cumulative_hours_min is not None:
            qs = qs.filter(cumulative_hours__gte=cumulative_hours_min)
        if cumulative_hours_max is not None:
            qs = qs.filter(cumulative_hours__lte=cumulative_hours_max)

        if timer_date_after and timer_date_before:
            qs = qs.filter(max_timer_date__gte=timer_date_after, min_timer_date__lte=timer_date_before)
        elif timer_date_after:
            qs = qs.filter(max_timer_date__gte=timer_date_after)
        elif timer_date_before:
            qs = qs.filter(min_timer_date__lte=timer_date_before)

        if assignee_name:
            qs = qs.filter(assignee_name__icontains=assignee_name)

        if assigned_by_name:
            qs = qs.filter(assigned_by_name__icontains=assigned_by_name)

        if search:
            qs = qs.filter(Q(name__icontains=search) | Q(id__icontains=search))

        qs = qs.order_by("-created_at", "id")

        rows = list(qs[:limit] if limit else qs[:500])

        result_rows = []
        for r in rows:
            tracking_period = f"{r['min_timer_date']} to {r['max_timer_date']}" if r["min_timer_date"] and r["max_timer_date"] else "—"
            if r["min_timer_date"] and r["max_timer_date"]:
                tracking_period = f"{r['min_timer_date']} to {r['max_timer_date']}"
            elif r["min_timer_date"]:
                tracking_period = str(r["min_timer_date"])
            elif r["max_timer_date"]:
                tracking_period = str(r["max_timer_date"])
            else:
                tracking_period = "—"

            result_rows.append({
                "ID": r["id"],
                "Name": r["name"],
                "Project": r["project_name"],
                "Client": r["client_name"],
                "Due At": r["due_at"],
                "Assigned By": r["assigned_by_name"],
                "Assignee": r["assignee_name"],
                "Tracked Hours": r["cumulative_hours"] or 0,
                "Tracking Period": tracking_period,
                "Invoice ID": r["invoice_id"],
                "Status": r["status"],
                "Created At": r["created_at"],
                "Updated At": r["updated_at"],
            })

        return {"filters_applied": {
            "project": project,
            "status": status,
            "client": client,
            "assignee_name": assignee_name,
            "assigned_by_name": assigned_by_name,
            "created_at_after": created_at_after,
            "created_at_before": created_at_before,
            "updated_at_after": updated_at_after,
            "updated_at_before": updated_at_before,
            "due_at_after": due_at_after,
            "due_at_before": due_at_before,
            "is_timer_billable": is_timer_billable,
            "cumulative_hours_min": cumulative_hours_min,
            "cumulative_hours_max": cumulative_hours_max,
            "timer_date_after": timer_date_after,
            "timer_date_before": timer_date_before,
            "search": search,
            "period": period,
            "limit": limit,
        }, "row_count": len(result_rows), "rows": result_rows}

    async def _arun(self, **kwargs) -> dict[str, Any]:
        return await sync_to_async(self._run)(**kwargs)


class ProjectTimeTrackingReportInput(BaseModel):
    client: str | None = Field(default=None, description="Comma-separated client IDs to filter by. Example: '1,2,3'")
    status: str | None = Field(default=None, description="Comma-separated project statuses. Example: 'in_progress,completed,pending'")
    created_at_after: str | None = Field(default=None, description="Created at start date (YYYY-MM-DD)")
    created_at_before: str | None = Field(default=None, description="Created at end date (YYYY-MM-DD)")
    updated_at_after: str | None = Field(default=None, description="Updated at start date (YYYY-MM-DD)")
    updated_at_before: str | None = Field(default=None, description="Updated at end date (YYYY-MM-DD)")
    cumulative_hours_min: float | None = Field(default=None, description="Minimum tracked hours")
    cumulative_hours_max: float | None = Field(default=None, description="Maximum tracked hours")
    search: str | None = Field(default=None, description="Search by project name or ID (partial match)")
    period: str | None = Field(default=None, description="Time period shortcut (e.g. 'this month', 'last week')")
    limit: int | None = Field(default=500, description="Maximum rows to return. Default 500.")


class GetProjectTimeTrackingReportTool(BaseTool):
    name: str = "get_project_time_tracking_report"
    description: str = (
        "Returns project time tracking report with tracked hours and dates. "
        "Use for project billing, time analysis, and client project tracking. "
        "Supports filtering by client, status, dates, hours, and more."
    )
    args_schema: Type[BaseModel] = ProjectTimeTrackingReportInput

    def _run(
        self,
        client: str | None = None,
        status: str | None = None,
        created_at_after: str | None = None,
        created_at_before: str | None = None,
        updated_at_after: str | None = None,
        updated_at_before: str | None = None,
        cumulative_hours_min: float | None = None,
        cumulative_hours_max: float | None = None,
        search: str | None = None,
        period: str | None = None,
        limit: int | None = 500,
    ) -> dict[str, Any]:
        from datetime import timedelta
        from django.db.models import Q, F, Value, Subquery, IntegerField, OuterRef, Min, Max
        from django.db.models.functions import Extract, Round, Coalesce
        from django.db.models import FloatField
        from project.models import Project, TimeTracker

        user_id, user_role = _get_user_context()

        time_trackers = TimeTracker.objects.filter(
            Q(task__project_id=OuterRef("pk"))
            | Q(task__parent__project_id=OuterRef("pk"))
            | Q(task__parent_version__project_id=OuterRef("pk")),
        )
        tracker_agg = (
            time_trackers.order_by()
            .values(_group=Value(1, output_field=IntegerField()))
            .annotate(
                total=Sum("total_duration", default=timedelta(0)),
                min_date=Min("date"),
                max_date=Max("date"),
            )
        )
        duration_subq = tracker_agg.values("total")[:1]
        min_date_subq = tracker_agg.values("min_date")[:1]
        max_date_subq = tracker_agg.values("max_date")[:1]

        qs = (
            Project.objects.annotate(
                cumulative_hours=Round(
                    Coalesce(
                        ExpressionWrapper(
                            Extract(Subquery(duration_subq), "epoch")
                            / Value(3600.0),
                            output_field=FloatField(),
                        ),
                        0.0,
                    ),
                    2,
                ),
                min_timer_date=Subquery(min_date_subq),
                max_timer_date=Subquery(max_date_subq),
                client_name=F("client__name"),
            )
            .values(
                "id",
                "name",
                "cumulative_hours",
                "min_timer_date",
                "max_timer_date",
                "created_at",
                "updated_at",
                "status",
                "client_name",
                "client_id",
            )
        )

        if period:
            p_start, p_end = parse_period(period)
            qs = qs.filter(created_at__date__range=(p_start, p_end))
        else:
            if created_at_after:
                qs = qs.filter(created_at__date__gte=created_at_after)
            if created_at_before:
                qs = qs.filter(created_at__date__lte=created_at_before)

        if updated_at_after:
            qs = qs.filter(updated_at__date__gte=updated_at_after)
        if updated_at_before:
            qs = qs.filter(updated_at__date__lte=updated_at_before)

        if client:
            client_ids = [c.strip() for c in client.split(",") if c.strip().isdigit()]
            if client_ids:
                qs = qs.filter(client_id__in=client_ids)

        if status:
            status_list = [s.strip() for s in status.split(",") if s.strip()]
            if status_list:
                qs = qs.filter(status__in=status_list)

        if cumulative_hours_min is not None:
            qs = qs.filter(cumulative_hours__gte=cumulative_hours_min)
        if cumulative_hours_max is not None:
            qs = qs.filter(cumulative_hours__lte=cumulative_hours_max)

        if search:
            qs = qs.filter(Q(name__icontains=search) | Q(id__icontains=search))

        qs = qs.order_by("-created_at", "id")

        rows = list(qs[:limit] if limit else qs[:500])

        result_rows = []
        for r in rows:
            if r["min_timer_date"] and r["max_timer_date"]:
                tracking_period = f"{r['min_timer_date']} to {r['max_timer_date']}"
            elif r["min_timer_date"]:
                tracking_period = str(r["min_timer_date"])
            elif r["max_timer_date"]:
                tracking_period = str(r["max_timer_date"])
            else:
                tracking_period = "—"

            result_rows.append({
                "ID": r["id"],
                "Project": r["name"],
                "Client Name": r["client_name"],
                "Status": r["status"],
                "Tracked Hours": r["cumulative_hours"] or 0,
                "Tracking Period": tracking_period,
                "Created At": r["created_at"],
                "Updated At": r["updated_at"],
            })

        return {"filters_applied": {
            "client": client,
            "status": status,
            "created_at_after": created_at_after,
            "created_at_before": created_at_before,
            "updated_at_after": updated_at_after,
            "updated_at_before": updated_at_before,
            "cumulative_hours_min": cumulative_hours_min,
            "cumulative_hours_max": cumulative_hours_max,
            "search": search,
            "period": period,
            "limit": limit,
        }, "row_count": len(result_rows), "rows": result_rows}

    async def _arun(self, **kwargs) -> dict[str, Any]:
        return await sync_to_async(self._run)(**kwargs)


class ShipmentReportFiltersInput(BaseModel):
    client: int | None = Field(default=None, description="Client ID to filter by")
    order: int | None = Field(default=None, description="Order ID to filter by")
    status: str | None = Field(default=None, description="Shipment status")
    ship_via: str | None = Field(default=None, description="Carrier name (partial)")
    from_date: str | None = Field(default=None, description="Start date (YYYY-MM-DD)")
    to_date: str | None = Field(default=None, description="End date (YYYY-MM-DD)")
    search: str | None = Field(default=None, description="Search tracking, recipient, order code, client name")
    period: str | None = Field(default=None, description="Period (e.g. 'this month')")
    limit: int | None = Field(default=500, description="Max results")


class GetShipmentReportTool(BaseTool):
    name: str = "get_shipment_report"
    description: str = "Returns shipment report with tracking, status, amounts."

    args_schema: Type[BaseModel] = ShipmentReportFiltersInput

    def _run(
        self,
        client: int | None = None,
        order: int | None = None,
        status: str | None = None,
        ship_via: str | None = None,
        from_date: str | None = None,
        to_date: str | None = None,
        search: str | None = None,
        period: str | None = None,
        limit: int | None = 500,
    ) -> dict[str, Any]:
        from django.db.models import Q
        from client.models import Shipment

        qs = Shipment.objects.select_related("client", "order").filter(is_shipstation_order=False)

        q = Q()

        if period:
            p_start, p_end = parse_period(period)
            qs = qs.filter(created_at__date__range=(p_start, p_end))
        else:
            if from_date:
                q &= Q(created_at__date__gte=from_date)
            if to_date:
                q &= Q(created_at__date__lte=to_date)

        if client:
            qs = qs.filter(client_id=client)
        if order:
            qs = qs.filter(order_id=order)
        if status:
            qs = qs.filter(status=status)
        if ship_via:
            qs = qs.filter(ship_via__icontains=ship_via)

        if search:
            qs = qs.filter(
                Q(tracking_number__icontains=search)
                | Q(shipstation_shipment_id__icontains=search)
                | Q(recipient__icontains=search)
                | Q(order__code__icontains=search)
                | Q(client__name__icontains=search)
                | Q(service__icontains=search)
            )

        qs = qs.order_by("-created_at")

        rows = list(qs[:limit] if limit else qs[:500])

        result_rows = []
        for r in rows:
            result_rows.append({
                "ID": r.id,
                "Tracking Number": r.tracking_number,
                "ShipStation ID": r.shipstation_shipment_id,
                "Status": r.status,
                "Status Description": r.status_description,
                "Client": r.client.name if r.client else None,
                "Order": r.order.code if r.order else None,
                "Recipient": r.recipient,
                "Ship Via": r.ship_via,
                "Service": r.service,
                "Zone": r.zone,
                "Subtotal": float(r.subtotal) if r.subtotal else 0,
                "Tax Amount": float(r.tax_amount) if r.tax_amount else 0,
                "Amount": float(r.amount) if r.amount else 0,
                "Placed At": str(r.placed_at.date()) if r.placed_at else None,
                "Delivered At": str(r.delivered_at.date()) if r.delivered_at else None,
                "Created At": str(r.created_at.date()) if r.created_at else None,
            })

        return {"row_count": len(result_rows), "rows": result_rows}

    async def _arun(self, **kwargs) -> dict[str, Any]:
        return await sync_to_async(self._run)(**kwargs)