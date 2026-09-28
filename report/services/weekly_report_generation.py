import datetime

from django.db.models import Q
from django.utils import timezone

from client.constants import OrderStatusChoices as CustomerOrderStatusChoices
from client.constants import ShipmentStatusChoices
from client.models import Order as CustomerOrder
from client.models import Shipment
from project.constants import TaskStatusChoices
from project.models import Task
from purchase_order.constants import OrderStatusChoices as PurchaseOrderStatusChoices
from purchase_order.models import Order as PurchaseOrder
from report.models import WeeklyStatusReport, WeeklyStatusReportItem

TASK_PRIORITY = [
    "draft",
    "awaiting_approval",
    "pending",
    "paused",
    "blocked",
    "in_progress",
    "revisions_required",
    "submitted",
    "review",
    "completed",
    "cancelled",
    "archived",
]
CUSTOMER_ORDER_PRIORITY = [
    "pending",
    "confirmed",
    "in_progress",
    "in_delivery",
    "po_received",
    "delivered",
    "billed",
    "paid",
    "cancelled",
]
PURCHASE_ORDER_PRIORITY = [
    "pending",
    "placed",
    "accepted",
    "in_transit",
    "out_for_delivery",
    "delivered",
    "processed",
    "returned",
    "canceled",
]
SHIPMENT_PRIORITY = [
    "pending",
    "placed",
    "accepted",
    "in_transit",
    "out_for_delivery",
    "delivered",
    "returned",
    "canceled",
]


def _status_q(statuses, start, end):
    query = Q()
    for status in statuses:
        query |= Q(**{f"{status}_at__date__range": (start, end)})
    return query


def _best_status(obj, statuses, start, end):
    best = None
    for index, status in enumerate(statuses):
        value = getattr(obj, f"{status}_at", None)
        if not value:
            continue
        changed_on = timezone.localdate(value)
        if not (start <= changed_on <= end):
            continue
        if best is None or index > best[0]:
            best = (index, status, value)
    if best is None:
        return None
    return best[1], best[2]


def _section(status):
    if status == "pending":
        return "up_next"
    if status in ("returned", "incomplete"):
        return "blocked"
    return "moved"


def _item(report, obj, client, task, label, status_label, value, section):
    return WeeklyStatusReportItem(
        report=report,
        task=task,
        comment=f"{label} moved to {status_label}",
        client=client,
        section=section,
        content_object=obj,
        action_performed_on=value,
    )


def build_weekly_report_from_tasks(report: WeeklyStatusReport):
    start = report.start_date
    end = report.end_date
    labels = dict(TaskStatusChoices.choices)
    items = []
    tasks = Task.objects.filter(_status_q(TASK_PRIORITY, start, end)).select_related(
        "project", "project__client"
    )
    for task in tasks.iterator():
        best = _best_status(task, TASK_PRIORITY, start, end)
        if not best or not task.project_id or not task.project.client_id:
            continue
        status, value = best
        section = _section(task.status)
        if task.status == TaskStatusChoices.REVIEW:
            section = "client_awaiting"
        elif task.status in (TaskStatusChoices.BLOCKED, TaskStatusChoices.PAUSED):
            section = "blocked"
        items.append(
            _item(
                report,
                task,
                task.project.client,
                task,
                task.name,
                labels[status],
                value,
                section,
            )
        )
    return items


def build_weekly_report_from_customer_orders(report: WeeklyStatusReport):
    start = report.start_date
    end = report.end_date
    labels = dict(CustomerOrderStatusChoices.choices)
    items = []
    orders = CustomerOrder.objects.filter(
        _status_q(CUSTOMER_ORDER_PRIORITY, start, end)
    ).select_related("client", "project", "project__client", "task")
    for order in orders.iterator():
        best = _best_status(order, CUSTOMER_ORDER_PRIORITY, start, end)
        client = order.client or getattr(order.project, "client", None)
        if not best or client is None:
            continue
        status, value = best
        label = f"Order {order.code or order.pk}"
        items.append(
            _item(
                report,
                order,
                client,
                order.task,
                label,
                labels[status],
                value,
                _section(order.status),
            )
        )
    return items


def build_weekly_report_from_purchase_orders(report: WeeklyStatusReport):
    start = report.start_date
    end = report.end_date
    labels = dict(PurchaseOrderStatusChoices.choices)
    items = []
    orders = PurchaseOrder.objects.filter(
        _status_q(PURCHASE_ORDER_PRIORITY, start, end)
    ).select_related(
        "sale_order",
        "sale_order__client",
        "task",
        "task__project",
        "task__project__client",
    )
    for order in orders.iterator():
        best = _best_status(order, PURCHASE_ORDER_PRIORITY, start, end)
        client = getattr(order.sale_order, "client", None) or getattr(
            getattr(order.task, "project", None), "client", None
        )
        if not best or client is None:
            continue
        status, value = best
        label = order.name or f"PO {order.code or order.pk}"
        items.append(
            _item(
                report,
                order,
                client,
                order.task,
                label,
                labels[status],
                value,
                _section(order.status),
            )
        )
    return items


def build_weekly_report_from_shipments(report: WeeklyStatusReport):
    start = report.start_date
    end = report.end_date
    labels = dict(ShipmentStatusChoices.choices)
    items = []
    shipments = Shipment.objects.filter(
        _status_q(SHIPMENT_PRIORITY, start, end)
    ).select_related("client", "order", "order__client", "task")
    for shipment in shipments.iterator():
        best = _best_status(shipment, SHIPMENT_PRIORITY, start, end)
        client = shipment.client or getattr(shipment.order, "client", None)
        if not best or client is None:
            continue
        status, value = best
        label = "Shipment " + (shipment.tracking_number or f"SHP-{shipment.pk}")
        items.append(
            _item(
                report,
                shipment,
                client,
                shipment.task,
                label,
                labels[status],
                value,
                _section(shipment.status),
            )
        )
    return items


def create_weekly_status_report(
    weekly_status_report: WeeklyStatusReport,
    start_date: datetime.date | None = None,
    end_date: datetime.date | None = None,
) -> WeeklyStatusReport:
    if not (start_date or weekly_status_report.start_date) or not (
        end_date or weekly_status_report.end_date
    ):
        today = timezone.localdate()
        start_date = today - datetime.timedelta(days=today.weekday())
        end_date = start_date + datetime.timedelta(days=6)
        weekly_status_report.start_date = start_date
        weekly_status_report.end_date = end_date

    tasks = build_weekly_report_from_tasks(weekly_status_report)
    customer_orders = build_weekly_report_from_customer_orders(weekly_status_report)
    purchase_orders = build_weekly_report_from_purchase_orders(weekly_status_report)
    shipments = build_weekly_report_from_shipments(weekly_status_report)
    weekly_status_report.contributing_factors = {
        "tasks": len(tasks),
        "customer_orders": len(customer_orders),
        "purchase_orders": len(purchase_orders),
        "shipments": len(shipments),
    }
    weekly_status_report.save()
    WeeklyStatusReportItem.objects.bulk_create(
        tasks + customer_orders + purchase_orders + shipments
    )
    return weekly_status_report
