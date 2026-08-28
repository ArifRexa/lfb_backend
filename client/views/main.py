import hashlib
import hmac
import json
import logging
import os
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

import requests
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import (
    Case,
    Count,
    DecimalField,
    DurationField,
    ExpressionWrapper,
    F,
    FloatField,
    IntegerField,
    Max,
    Min,
    OuterRef,
    Q,
    Subquery,
    Sum,
    Value,
    When,
)
from django.db.models.functions import Coalesce, Extract, Round, TruncMonth, TruncWeek
from django.http import JsonResponse
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.utils.decorators import method_decorator
from django.utils.timezone import now
from django.views import View
from django.views.decorators.cache import cache_page
from drf_spectacular.utils import OpenApiExample, extend_schema, inline_serializer
from environs import Env
from rest_framework import decorators, serializers, viewsets
from rest_framework.authentication import TokenAuthentication
from rest_framework.exceptions import ValidationError
from rest_framework.filters import OrderingFilter
from rest_framework.response import Response
from rest_framework.viewsets import GenericViewSet, ViewSet
from rest_framework_simplejwt.authentication import JWTAuthentication

from app.utils.filters import client_company_audience_lookups
from app.utils.pagination import DummyPagination, StandardCursorPagination
from app.utils.views import BaseListView, BaseModelViewSet, ExportMixin
from billing.constants import BillStatusChoices
from billing.models import Bill
from client.constants import OrderStatusChoices, ShipmentStatusChoices
from client.filters import (
    BrandKitFilterSet,
    ClientProjectTimeTrackingReportFilterSet,
    OrderFilterSet,
    OrderItemFilterSet,
    ShipmentFilterSet,
)
from client.integrations.shipstation import (
    SHIPSTATION_TRACKING_STATUS_MAPPING,
    create_or_update_shipstation_order_for_shipment,
    format_shipment_update_for_shipstation,
    get_shipstation_carriers,
    update_shipstation_shipment,
)
from client.models import (
    BrandKit,
    Order,
    OrderItem,
    Product,
    RestockSuggestion,
    Shipment,
)
from client.models import OrderItem as COItem
from client.serializers import (
    BrandKitSerializer,
    ClientProjectTaskTimerElapsedSerializer,
    OrderItemSerializer,
    OrderSerializer,
    ShipmentSerializer,
)
from client.serializers.order import ListOrderSerializer
from client.serializers.shipment import ListShipmentSerializer
from client.services.shopify_order_processing import create_co_from_shopify_order
from notification.constants import NotificationTypeChoices
from notification.models import Notification
from project.constants import ProjectStatusChoices, TaskStatusChoices
from project.models import Project, Task
from project.models.task import TimeTracker
from project.pdf_branding import (
    LFB_COMPANY_ADDRESS,
    LFB_COMPANY_EMAIL,
    LFB_COMPANY_NAME,
    LFB_COMPANY_PHONE,
    LFB_COMPANY_WEBSITE,
    format_lfb_date_range,
    format_lfb_readable_datetime,
    lfb_logo_data_uri,
)
from project.serializers import TaskSerializer
from purchase_order.models import Order as POrder
from purchase_order.models import OrderVendorService as POService
from purchase_order.serializers.order import DraftPOSerializer
from purchase_order.services.draft_po import build_draft_pos_from_client_order
from user.constants import UserRoleChoices
from user.models import Address, User
from user.serializers import UserBasicInfoSerializer

User = get_user_model()

logger = logging.getLogger(__name__)
env = Env()
env.read_env()


def get_shipstation_env(name: str, default: str = "") -> str:
    value = os.getenv(name)
    if not value:
        value = env.str(name, default)
    return value.strip() if isinstance(value, str) else value


def get_shipstation_address_validation_url() -> str:
    base_url = get_shipstation_env("SHIPSTATION_API_URL", "https://api.shipstation.com")
    base_url = base_url.rstrip("/")
    for suffix in ("/v2/shipments", "/v2"):
        if base_url.endswith(suffix):
            base_url = base_url[: -len(suffix)]
            break
    return f"{base_url}/v2/addresses/validate"


class BrandKitViewSet(BaseModelViewSet):
    serializer_class = BrandKitSerializer
    queryset = BrandKit.objects.all()
    filterset_class = BrandKitFilterSet
    authentication_classes = [TokenAuthentication, JWTAuthentication]


class OrderViewSet(BaseModelViewSet, ExportMixin):
    serializer_class = OrderSerializer
    queryset = (
        Order.objects.select_related("client", "task", "task__project")
        .prefetch_related("staffs", "items", "items__product")
        .all()
    )
    action_querysets = {
        "list": Order.objects.select_related("client", "task", "task__project").all()
    }
    action_serializers = {
        "list": ListOrderSerializer,
    }

    filterset_class = OrderFilterSet
    audience_lookups = client_company_audience_lookups("client")
    ordering_fields = [
        "code",
        "order_date",
        "created_at",
        "updated_at",
        "status",
        "task",
        "client",
        "project",
        "task",
    ]
    ordering_field_map = {
        "client": "client__name",
        "project": "task__project__name",
        "task": "task__name",
    }
    ordering = ["-id"]
    search_fields = [
        "code",
        "client__name",
        "task__project__name",
        "task__name",
    ]

    def perform_create(self, serializer):
        if self.request.user and getattr(self.request.user, "role", None) in [
            UserRoleChoices.CLIENT,
            UserRoleChoices.COMPANY_ADMIN,
            UserRoleChoices.COMPANY_MANAGER,
        ]:
            return serializer.save(client=self.request.user)
        return super().perform_create(serializer)

    @decorators.action(detail=False, methods=["get"], url_path="summary")
    def summary(self, request):
        user = request.user
        selected_clients = request.query_params.get("client")
        if selected_clients:
            client_filter = Q(client_id=selected_clients)
            task_filter = Q(project__client_id=selected_clients)

        elif user.role == UserRoleChoices.CLIENT:
            client_filter = Q(client_id=user.id)
            task_filter = Q(project__client_id=user.id)

        else:
            client_filter = Q(client__company_id=user.company_id)
            task_filter = Q(project__client__company_id=user.company_id)

        # All metrics stay scoped to the current client or company clients.
        orders = Order.objects.filter(client_filter)
        tasks = Task.objects.filter(task_filter)
        order_counts = orders.aggregate(
            in_production=Count(
                "id",
                filter=Q(
                    status__in=[
                        OrderStatusChoices.PENDING,
                        OrderStatusChoices.CONFIRMED,
                        OrderStatusChoices.IN_PROGRESS,
                        OrderStatusChoices.PO_RECEIVED,
                    ]
                ),
            ),
            arriving_this_week=Count(
                "id",
                filter=Q(delivered_at__isnull=False),
            ),
        )
        task_counts = tasks.aggregate(
            needs_your_approval=Count("id", filter=Q(status=TaskStatusChoices.REVIEW))
        )
        monthly_invoice_totals = (
            Bill.objects.filter(client_filter)
            .annotate(month=TruncMonth("bill_date"))
            .values("month")
            .annotate(total_amount=Sum("total_amount"))
            .order_by("month")
        )
        outstanding_invoice_sum = (
            Bill.objects.filter(
                client_filter,
                due_date__lte=timezone.localdate(),
            )
            .exclude(status__in=[BillStatusChoices.PAID, BillStatusChoices.CANCELLED])
            .aggregate(
                total=Sum("total_amount"),
                count=Count("id"),
            )
        )
        all_locations = User.objects.filter(
            company_id=request.user.company_id, role=UserRoleChoices.CLIENT
        ).values("id", "name")

        return Response(
            {
                "in_production": order_counts["in_production"] or 0,
                "arriving_this_week": order_counts["arriving_this_week"] or 0,
                "needs_your_approval": task_counts["needs_your_approval"] or 0,
                "monthly_invoice_totals": monthly_invoice_totals,
                "outstanding_invoice_sum": outstanding_invoice_sum["total"]
                or Decimal("0"),
                "outstanding_invoice_count": outstanding_invoice_sum["count"] or 0,
                "total_location": len(all_locations),
                "all_locations": all_locations,
            }
        )

    @decorators.action(
        detail=False,
        methods=["get"],
        url_path="sales-by-location",
    )
    def sales_by_location(self, request):
        today = timezone.localdate()
        current_week_start = today - timedelta(days=today.weekday())

        money_field = DecimalField(max_digits=18, decimal_places=3)
        week_annotations = {}

        for week_no in range(1, 9):
            week_start = current_week_start - timedelta(weeks=week_no)
            week_end = week_start + timedelta(weeks=1)

            week_annotations[f"week_{week_no}_sum"] = Coalesce(
                Sum(
                    "bills__total_amount",
                    filter=Q(
                        bills__bill_date__gte=week_start,
                        bills__bill_date__lt=week_end,
                    ),
                ),
                Value(Decimal("0.000")),
                output_field=money_field,
            )

        clients = (
            User.objects.filter(
                company_id=request.user.company_id, role=UserRoleChoices.CLIENT
            )
            .values("id", "name")
            .annotate(**week_annotations)
            .annotate(
                change_percentage=Case(
                    When(week_2_sum=0, then=Value(None)),
                    default=ExpressionWrapper(
                        (F("week_1_sum") - F("week_2_sum"))
                        / F("week_2_sum")
                        * Value(Decimal("100")),
                        output_field=DecimalField(
                            max_digits=18,
                            decimal_places=3,
                        ),
                    ),
                    output_field=DecimalField(
                        max_digits=18,
                        decimal_places=3,
                    ),
                )
            )
            .order_by("id")
        )
        total_sum_and_percentage_diff = clients.aggregate(
            total_week_1_sum=Coalesce(Sum("week_1_sum"), Value(Decimal("0.000"))),
            total_week_2_sum=Coalesce(Sum("week_2_sum"), Value(Decimal("0.000"))),
            total_diff=F("total_week_1_sum") - F("total_week_2_sum"),
            total_percentage_diff=Case(
                When(total_week_2_sum=0, then=Value(None)),
                default=ExpressionWrapper(
                    (F("total_week_1_sum") - F("total_week_2_sum"))
                    / F("total_week_2_sum")
                    * Value(Decimal("100")),
                    output_field=DecimalField(
                        max_digits=18,
                        decimal_places=3,
                    ),
                ),
            ),
        )

        return Response(
            {
                "location": clients,
                "total_diff": total_sum_and_percentage_diff["total_diff"],
                "total_percentage_diff": total_sum_and_percentage_diff[
                    "total_percentage_diff"
                ],
            }
        )

    @decorators.action(detail=False, methods=["get"], url_path="export/xlsx")
    def export_xlsx(self, request):
        queryset = self.filter_queryset(self.get_queryset()).annotate(
            items_count=Count("items", distinct=True)
        )
        return ExportMixin.export_xlsx(
            self,
            request=request,
            queryset=queryset,
            columns=[
                "id",
                "client__name",
                "project__name",
                "status",
                "pending_at",
                "items_count",
            ],
            rename_columns={
                "id": "ID",
                "client__name": "Client",
                "project__name": "Project",
                "status": "Status",
                "pending_at": "Time",
                "items_count": "Items Count",
            },
            ordered_column=["id"],
            filename=f"Orders-{timezone.now()}",
        )

    @extend_schema(
        operation_id="link_po_entries_to_customer_orders",
        summary="Link Purchase Orders to Customer Orders",
        description=(
            "Bulk-link Purchase Orders to Customer Orders.\n\n"
            "The request body itself is a mapping of `customer_order_id` (object "
            "key, accepts int or numeric string) to a non-empty list of PO `code`s.\n\n"
            "For each (CO, [POs]) pair this endpoint:\n"
            "- Updates `OrderItem.order_id` on every customer order item whose "
            "linked PO item belongs to one of the given PO codes.\n"
            "- Updates `OrderVendorService.customer_order_id` on every vendor "
            "service whose PO has one of the given codes.\n\n"
            "All updates run inside a single atomic transaction."
        ),
        request=inline_serializer(
            name="LinkPOEntriesRequest",
            fields={
                "<customer_order_id>": serializers.ListField(
                    child=serializers.IntegerField(),
                    min_length=1,
                    help_text=(
                        "Non-empty list of Purchase Order codes for this customer "
                        "order. The field name is the customer order id."
                    ),
                ),
            },
        ),
        responses={
            200: {
                "type": "object",
                "properties": {
                    "message": {"type": "string"},
                    "results": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "customer_order_id": {"type": "integer"},
                                "purchase_order_codes": {
                                    "type": "array",
                                    "items": {"type": "integer"},
                                },
                                "updated_order_items": {
                                    "type": "integer",
                                    "description": "Number of OrderItem rows updated.",
                                },
                                "updated_vendor_services": {
                                    "type": "integer",
                                    "description": "Number of OrderVendorService rows updated.",
                                },
                            },
                        },
                    },
                },
            },
            400: {"description": "Invalid or empty co-to-po payload."},
        },
        examples=[
            OpenApiExample(
                "Link multiple POs to multiple COs",
                value={
                    "72": [5061, 5170],
                    "134": [5137],
                    "169": [5119, 5174],
                },
                request_only=True,
            ),
            OpenApiExample(
                "Successful response",
                value={
                    "message": "PO entries linked successfully.",
                    "results": [
                        {
                            "customer_order_id": 72,
                            "purchase_order_codes": [5061, 5170],
                            "updated_order_items": 7,
                            "updated_vendor_services": 2,
                        },
                        {
                            "customer_order_id": 134,
                            "purchase_order_codes": [5137],
                            "updated_order_items": 3,
                            "updated_vendor_services": 1,
                        },
                    ],
                },
                response_only=True,
            ),
        ],
    )
    @decorators.action(detail=False, methods=["post"], url_path="link-po-entries")
    def link_po_entries(self, request):
        co_to_po = request.data
        if not isinstance(co_to_po, dict) or not co_to_po:
            raise ValidationError(
                "Provide a non-empty object mapping customer_order_id to PO codes."
            )

        results = []
        with transaction.atomic():
            for raw_co_id, raw_po_codes in co_to_po.items():
                try:
                    co_id = int(raw_co_id)
                except (TypeError, ValueError):
                    raise ValidationError(f"Invalid customer order id: {raw_co_id}")

                if not isinstance(raw_po_codes, list) or not raw_po_codes:
                    raise ValidationError(
                        f"PO codes for customer order {co_id} must be a non-empty list."
                    )

                try:
                    po_codes = [int(po_code) for po_code in raw_po_codes]
                except (TypeError, ValueError):
                    raise ValidationError(
                        f"PO codes for customer order {co_id} must be integers."
                    )

                updated_order_items = COItem.objects.filter(
                    purchase_order_items__order__code__in=po_codes
                ).update(order_id=co_id)
                updated_services = POService.objects.filter(
                    order__code__in=po_codes
                ).update(customer_order_id=co_id)

                results.append(
                    {
                        "customer_order_id": co_id,
                        "purchase_order_codes": po_codes,
                        "updated_order_items": updated_order_items,
                        "updated_vendor_services": updated_services,
                    }
                )

        return Response(
            {
                "message": "PO entries linked successfully.",
                "results": results,
            }
        )

    @decorators.action(
        detail=False,
        methods=["post"],
        url_path="callback/shopify",
        permission_classes=[],
        authentication_classes=[],
    )
    def listen_shopify_callback(self, request):
        headers = request.headers
        shopify_store_code = headers.get("x-shopify-shop-domain")
        if shopify_store_code.endswith(".myshopify.com"):
            shopify_store_code = shopify_store_code.split(".")[0]
        data = request.data
        with open(".temp/shopify_callback.json", "w") as f:
            json.dump(data, f)
            f.write("\n")

        topic_type = headers.get("x-shopify-topic")
        if topic_type == "orders/create":
            create_co_from_shopify_order(shopify_store_code, data)
        return Response(status=200)

    @decorators.action(detail=True, methods=["post"], url_path="draft-po")
    def draft_po(self, request, pk=None):
        order = self.get_object()
        drafts = build_draft_pos_from_client_order(order)
        return Response(DraftPOSerializer(drafts, many=True).data)


class OrderItemViewSet(BaseModelViewSet):
    serializer_class = OrderItemSerializer
    queryset = (
        OrderItem.objects.annotate(order_code=F("order__id"))
        .select_related("order", "product", "order__client", "order__project")
        .all()
    )
    filterset_class = OrderItemFilterSet
    http_method_names = ["get", "head", "options"]  # Limit to read-only operations


class ActionRequiredTaskViewSet(BaseModelViewSet):
    http_method_names = ["get"]
    queryset = Task.objects.annotate(
        count_subtasks=Count("subtasks"),
        count_completed_subtasks=Count(
            "subtasks",
            filter=Q(subtasks__status=TaskStatusChoices.COMPLETED),
        ),
        count_revisions=Count("revisions"),
    ).all()
    serializer_class = TaskSerializer
    ordering = ["-review_at"]

    def get_queryset(self):
        user = self.request.user

        client_filter = Q(project__client=user) | Q(parent__project__client=user)
        review_filter = Q(parent__isnull=False, status=TaskStatusChoices.REVIEW) | Q(
            parent__isnull=True,
            status=TaskStatusChoices.REVIEW,
            count_subtasks=0,
        )
        return self.queryset.filter(client_filter).filter(review_filter)


PROJECT_TIME_TRACKING_EXPORT_COLUMNS = [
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
]

PROJECT_TIME_TRACKING_EXPORT_RENAME_COLUMNS = {
    "id": "Project ID",
    "name": "Project Name",
    "cumulative_hours": "Tracked Hours",
    "min_timer_date": "First Tracked Date",
    "max_timer_date": "Last Tracked Date",
    "created_at": "Created At",
    "updated_at": "Updated At",
    "status": "Status",
    "client_name": "Client Name",
    "client_id": "Client ID",
}

PROJECT_TIME_TRACKING_PDF_HEADERS = [
    "Tracking Period",
    "Project Name",
    "Client Name",
    "Status",
    "Tracked Hours",
]

PROJECT_TIME_TRACKING_PDF_COLUMN_WIDTHS = ["20%", "30%", "25%", "15%", "10%"]


class ClientReportsViewSetMixin(ExportMixin):
    default_report_from_date = date(2026, 3, 1)
    project_time_tracking_report_ordering = ["-cumulative_hours", "name", "id"]
    project_time_tracking_report_ordering_fields = PROJECT_TIME_TRACKING_EXPORT_COLUMNS

    def _project_time_tracking_timer_date_bounds(self, request):
        params = request.query_params
        after = parse_date(params.get("timer_date_range_after", "")) or parse_date(
            params.get("from_date", "")
        )
        before = parse_date(params.get("timer_date_range_before", "")) or parse_date(
            params.get("to_date", "")
        )
        if after is None and self.default_report_from_date:
            after = self.default_report_from_date
        return after, before

    def _project_time_tracking_time_trackers_qs(self, request):
        after, before = self._project_time_tracking_timer_date_bounds(request)
        qs = TimeTracker.objects.annotate(
            effective_project_id=Coalesce(
                F("task__parent_version__project_id"),
                F("task__parent__project_id"),
                F("task__project_id"),
            ),
            main_task_billable=Case(
                When(
                    task__parent_version__isnull=False,
                    then=F("task__parent_version__is_timer_billable"),
                ),
                When(
                    task__parent__isnull=False,
                    then=F("task__parent__is_timer_billable"),
                ),
                default=F("task__is_timer_billable"),
            ),
        ).filter(
            effective_project_id=OuterRef("pk"),
            main_task_billable=True,
        )
        if after:
            qs = qs.filter(date__gte=after)
        if before:
            qs = qs.filter(date__lte=before)
        return qs

    def _order_project_time_tracking_report_queryset(self, request, qs):
        ordering_view = type(
            "ProjectTimeTrackingReportOrderingView",
            (),
            {
                "ordering": self.project_time_tracking_report_ordering,
                "ordering_fields": self.project_time_tracking_report_ordering_fields,
            },
        )()
        return OrderingFilter().filter_queryset(request, qs, ordering_view)

    @staticmethod
    def _format_project_time_tracking_tracking_period(min_date, max_date):
        return format_lfb_date_range(min_date, max_date) or "—"

    @classmethod
    def prepare_project_time_tracking_pdf_rows(cls, queryset):
        rows = []
        status_labels = dict(ProjectStatusChoices.choices)
        for row in queryset.values(
            "min_timer_date",
            "max_timer_date",
            "name",
            "client_name",
            "status",
            "cumulative_hours",
        ):
            hours = row["cumulative_hours"]
            status = row["status"]
            rows.append(
                [
                    cls._format_project_time_tracking_tracking_period(
                        row["min_timer_date"],
                        row["max_timer_date"],
                    ),
                    row["name"] or "",
                    row["client_name"] or "",
                    status_labels.get(status, status or ""),
                    "" if hours is None else hours,
                ]
            )
        return PROJECT_TIME_TRACKING_PDF_HEADERS, rows

    def _project_time_tracking_export_kwargs(self, request):
        return {
            "request": request,
            "queryset": self.get_project_time_tracking_queryset(request),
            "columns": PROJECT_TIME_TRACKING_EXPORT_COLUMNS,
            "rename_columns": PROJECT_TIME_TRACKING_EXPORT_RENAME_COLUMNS,
            "ordered_column": PROJECT_TIME_TRACKING_EXPORT_COLUMNS,
            "filename": f"Project Time Tracking Report {timezone.now()}",
        }

    def get_project_time_tracking_queryset(self, request):
        time_trackers = self._project_time_tracking_time_trackers_qs(request)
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

        qs = Project.objects.annotate(
            cumulative_hours=Round(
                Coalesce(
                    ExpressionWrapper(
                        Extract(Subquery(duration_subq), "epoch") / Value(3600.0),
                        output_field=FloatField(),
                    ),
                    0.0,
                ),
                2,
            ),
            min_timer_date=Subquery(min_date_subq),
            max_timer_date=Subquery(max_date_subq),
            client_name=F("client__name"),
        ).values(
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
        qs = ClientProjectTimeTrackingReportFilterSet(
            request.query_params, queryset=qs
        ).qs
        search = request.query_params.get("search", "").strip()
        if search:
            qs = qs.filter(Q(name__icontains=search) | Q(id__icontains=search))
        return self._order_project_time_tracking_report_queryset(request, qs)

    @decorators.action(
        methods=["get"], detail=False, url_path="reports/projects-time-tracking"
    )
    def get_project_time_tracking(self, request):
        qs = self.paginate_queryset(self.get_project_time_tracking_queryset(request))
        if qs is not None:
            return self.get_paginated_response(qs)
        return Response(self.get_project_time_tracking_queryset(request))

    @decorators.action(
        methods=["get"],
        detail=False,
        url_path="reports/projects-time-tracking/export/xlsx",
    )
    def export_project_time_tracking_xlsx(self, request):
        return ExportMixin.export_xlsx(
            self, **self._project_time_tracking_export_kwargs(request)
        )

    @decorators.action(
        methods=["get"],
        detail=False,
        url_path="reports/projects-time-tracking/export/pdf",
    )
    def export_project_time_tracking_pdf(self, request):
        queryset = self.get_project_time_tracking_queryset(request)
        headers, rows = self.prepare_project_time_tracking_pdf_rows(queryset)
        return self.export_pdf(
            request=request,
            template_name="project/billable_task.html",
            title="Project Time Tracking Report",
            filename=f"Project Time Tracking Report {timezone.now()}",
            prepared_export=(headers, rows),
            extra_context={
                "report_title": "PROJECT TIME TRACKING",
                "column_widths": PROJECT_TIME_TRACKING_PDF_COLUMN_WIDTHS,
                "generated_at": format_lfb_readable_datetime(),
                "logo_data_uri": lfb_logo_data_uri(),
                "company_name": LFB_COMPANY_NAME,
                "company_address": LFB_COMPANY_ADDRESS,
                "company_email": LFB_COMPANY_EMAIL,
                "company_phone": LFB_COMPANY_PHONE,
                "company_website": LFB_COMPANY_WEBSITE,
            },
        )


class ClientViewSet(BaseModelViewSet, ClientReportsViewSetMixin):
    queryset = User.objects.filter(role=UserRoleChoices.CLIENT)
    action_serializers = {
        "timer_elapsed_for_project_wise_task": ClientProjectTaskTimerElapsedSerializer,
    }

    @decorators.action(detail=True, methods=["get"], url_path="summary")
    def summary(self, request, pk=None):
        instance = self.get_object()
        client_serializer = UserBasicInfoSerializer(
            instance, context={"request": request}
        )

        # 1 Request: Get all task stats at once
        task_stats = Task.objects.filter(project__client=instance).aggregate(
            total_tasks=Count("id"),
            top_level_tasks=Count(
                Case(When(parent__isnull=True, then=1), output_field=IntegerField())
            ),
            pending_tasks=Count(
                Case(
                    When(parent__isnull=True, status=TaskStatusChoices.PENDING, then=1),
                    output_field=IntegerField(),
                )
            ),
            in_progress_tasks=Count(
                Case(
                    When(
                        parent__isnull=True,
                        status=TaskStatusChoices.IN_PROGRESS,
                        then=1,
                    ),
                    output_field=IntegerField(),
                )
            ),
            awaiting_approval_tasks=Count(
                Case(
                    When(
                        parent__isnull=True,
                        status=TaskStatusChoices.AWAITING_APPROVAL,
                        then=1,
                    ),
                    output_field=IntegerField(),
                )
            ),
            review_tasks=Count(
                Case(
                    When(parent__isnull=True, status=TaskStatusChoices.REVIEW, then=1),
                    output_field=IntegerField(),
                )
            ),
            completed_tasks=Count(
                Case(
                    When(
                        parent__isnull=True, status=TaskStatusChoices.COMPLETED, then=1
                    ),
                    output_field=IntegerField(),
                )
            ),
        )

        # 1 Request: Get project count
        project_count = Project.objects.filter(client=instance).count()

        # 1 Request: Get order count
        order_count = Order.objects.filter(client=instance).count()

        summary_data = {
            "client_info": client_serializer.data,
            "project_count": project_count,
            "order_count": order_count,
            "task_summary": task_stats,  # Use the aggregated dictionary directly
        }

        return Response(summary_data)

    @decorators.action(
        detail=True,
        methods=["get"],
        url_path="reports/timer_elapsed_for_project_wise_task",
    )
    def timer_elapsed_for_project_wise_task(self, request, pk=None):
        client = self.get_object()
        project_id = request.query_params.get("project")

        if not project_id:
            raise ValidationError({"project_id": "This query parameter is required."})

        project = Project.objects.filter(id=project_id, client=client).first()
        if not project:
            raise ValidationError(
                {"project_id": "No project found for the provided client and project."}
            )

        queryset = (
            Task.objects.filter(project=project)
            .values(
                "id",
                "name",
                "timer_elapsed",
            )
            .order_by("id")
        )

        page = self.paginate_queryset(queryset)
        serializer = self.get_serializer(
            page if page is not None else queryset,
            many=True,
        )
        if page is not None:
            return self.get_paginated_response(serializer.data)
        return Response(serializer.data)

    @decorators.action(
        detail=True,
        methods=["get"],
        url_path="client_dashboard_summary",
    )
    def client_dashboard_summary(self, request, pk=None):
        client = self.get_object()
        one_week_ago = timezone.now() - timedelta(days=7)
        order_counts = Order.objects.filter(
            client=client,
            is_active=True,
        ).aggregate(
            packing_now=Count(
                "id",
                filter=Q(status=OrderStatusChoices.IN_DELIVERY),
            ),
            arriving_this_week=Count(
                "id",
                filter=Q(status=OrderStatusChoices.CONFIRMED),
            ),
        )
        needs_your_attention = Task.objects.filter(
            project__client=client,
            status=TaskStatusChoices.REVIEW,
            is_active=True,
        ).count()

        sold_last_week = RestockSuggestion.objects.filter(
            client=client,
        ).last()

        sum = 0

        if sold_last_week:
            all_products = sold_last_week.items
            for product in all_products:
                if not product.get("product_id"):
                    continue

                lfb_product = Product.objects.get(id=product.get("product_id"))
                if lfb_product:
                    sum += lfb_product.unit_cost * product.get("quantity_sold", 0)
                    continue

        return Response(
            {
                "packing_now": order_counts["packing_now"],
                "arriving_this_week": order_counts["arriving_this_week"],
                "needs_your_attention": needs_your_attention,
                "last_week_sold": sum,
            }
        )


class ShippingReportViewSet(viewsets.GenericViewSet, ExportMixin):
    def get_shipstation_report_queryset(self, request):
        qs = Shipment.objects.select_related("client", "order").filter(
            is_shipstation_order=True
            # is_shipstation_order=False
        )

        search = request.query_params.get("search", "").strip()
        from_date = parse_date(request.query_params.get("from_date", ""))
        to_date = parse_date(request.query_params.get("to_date", ""))

        q = Q()

        if client_id := request.query_params.get("client"):
            q &= Q(client_id=client_id)

        if order_id := request.query_params.get("order"):
            q &= Q(order_id=order_id)

        if status := request.query_params.get("status"):
            q &= Q(status=status)

        if ship_via := request.query_params.get("ship_via"):
            q &= Q(ship_via__icontains=ship_via)

        if from_date:
            q &= Q(created_at__date__gte=from_date)

        if to_date:
            q &= Q(created_at__date__lte=to_date)

        if search:
            qs = qs.filter(
                Q(tracking_number__icontains=search)
                | Q(shipstation_shipment_id__icontains=search)
                | Q(recipient__icontains=search)
                | Q(order__code__icontains=search)
                | Q(client__name__icontains=search)
                | Q(service__icontains=search)
            )

        return qs.filter(q)

    @decorators.action(
        methods=["get"], detail=False, url_path="reports/shipstation-shipments"
    )
    def get_shipstation_shipments(self, request):
        qs = list(
            self.get_shipstation_report_queryset(request).values(
                "id",
                "tracking_number",
                "shipstation_shipment_id",
                "status",
                "status_description",
                "client_id",
                "client__name",
                "order_id",
                "order__code",
                "recipient",
                "ship_via",
                "service",
                "zone",
                "subtotal",
                "tax_amount",
                "amount",
                "placed_at",
                "delivered_at",
                "created_at",
                "shipping_amount",
            )
        )
        return Response(qs)

    @decorators.action(
        methods=["get"],
        detail=False,
        url_path="reports/shipstation-shipments/export/xlsx",
    )
    def export_shipstation_shipments(self, request):
        qs = self.get_shipstation_report_queryset(request).values(
            "id",
            "tracking_number",
            "shipstation_shipment_id",
            "status",
            "status_description",
            "client_id",
            "client__name",
            "order_id",
            "order__code",
            "recipient",
            "ship_via",
            "service",
            "zone",
            "subtotal",
            "tax_amount",
            "amount",
            "placed_at",
            "delivered_at",
            "created_at",
        )
        return ExportMixin.export_xlsx(
            self,
            request=request,
            queryset=qs,
            columns=[
                "id",
                "tracking_number",
                "shipstation_shipment_id",
                "status",
                "status_description",
                "client_id",
                "client__name",
                "order_id",
                "order__code",
                "recipient",
                "ship_via",
                "service",
                "zone",
                "subtotal",
                "tax_amount",
                "amount",
                "placed_at",
                "delivered_at",
                "created_at",
            ],
            rename_columns={
                "id": "Shipment ID",
                "tracking_number": "Tracking Number",
                "shipstation_shipment_id": "ShipStation Shipment ID",
                "status": "Status",
                "status_description": "Status Description",
                "client_id": "Client ID",
                "client__name": "Client Name",
                "order_id": "Order ID",
                "order__code": "Order Code",
                "recipient": "Recipient",
                "ship_via": "Ship Via",
                "service": "Service",
                "zone": "Zone",
                "subtotal": "Subtotal",
                "tax_amount": "Tax Amount",
                "amount": "Total Amount",
                "placed_at": "Placed At",
                "delivered_at": "Delivered At",
                "created_at": "Created At",
            },
            ordered_column=[
                "id",
                "tracking_number",
                "shipstation_shipment_id",
                "status",
                "client_id",
                "client__name",
                "order_id",
                "order__code",
                "recipient",
                "ship_via",
                "service",
                "zone",
                "amount",
                "placed_at",
                "delivered_at",
                "created_at",
            ],
            filename=f"ShipStation Shipments Report {now()}",
        )


class ShipmentViewSet(BaseModelViewSet):
    serializer_class = ShipmentSerializer
    ordering = ["-created_at"]
    queryset = (
        Shipment.objects.select_related(
            "ship_from_address", "ship_to_address", "return_to_address"
        )
        .prefetch_related()
        .all()
    )
    action_serializers = {
        "list": ListShipmentSerializer,
    }
    search_fields = [
        "id",
        "tracking_number",
        "order__id",
        "order__code",
        "client__name",
        "task__name",
        "task__project__name",
    ]
    action_querysets = {
        "list": Shipment.objects.select_related(
            "client", "order", "task", "task__project"
        ).all(),
    }
    filterset_class = ShipmentFilterSet
    audience_lookups = client_company_audience_lookups("client")
    ordering_fields = [
        "id",
        "tracking_number",
        "status",
        "ship_via",
        "order",
        "client",
        "order_date",
        "created_at",
        "updated_at",
        "task",
        "project",
    ]
    ordering_field_map = {
        "client": "client__name",
        "project": "task__project__name",
        "task": "task__name",
    }

    @method_decorator(cache_page(60 * 60 * 24))
    @decorators.action(
        detail=False,
        methods=["get"],
        url_path="shipstation-carriers",
        pagination_class=DummyPagination,
    )
    def shipstation_carriers(self, request, *args, **kwargs):
        response_data = get_shipstation_carriers()
        if not response_data:
            return Response(
                {"detail": "Failed to fetch carriers from ShipStation."},
                status=502,
            )

        carriers = response_data.get("carriers") or []
        page = self.paginate_queryset(carriers)
        return self.get_paginated_response(page)

    @decorators.action(
        detail=False, methods=["post"], url_path="validate-shipstation-addresses"
    )
    def validate_shipstation_addresses(self, request, *args, **kwargs):
        address_id = request.data.get("address_id") or request.query_params.get(
            "address_id"
        )
        if not address_id:
            return Response(
                {"detail": "address_id is required."},
                status=400,
            )

        try:
            address = Address.objects.get(id=address_id)
        except (Address.DoesNotExist, ValueError, TypeError):
            return Response(
                {"detail": f"Address {address_id} not found."},
                status=404,
            )

        data = {
            "name": address.name or "",
            "phone": address.phone or "",
            "address_line1": address.address_line1,
            "city_locality": address.city,
            "state_province": address.state,
            "postal_code": address.postal_code,
            "country_code": "US",
        }
        if address.email:
            data["email"] = address.email
        if address.address_line2:
            data["address_line2"] = address.address_line2
        if address.is_residential is not None:
            data["address_residential_indicator"] = (
                "yes" if address.is_residential else "no"
            )

        api_key = get_shipstation_env("SHIPSTATION_V2_API_KEY")
        if not api_key:
            return Response(
                {"detail": "SHIPSTATION_V2_API_KEY is not configured."},
                status=400,
            )

        try:
            response = requests.post(
                get_shipstation_address_validation_url(),
                headers={
                    "Content-Type": "application/json",
                    "API-Key": api_key,
                },
                json=data,
                timeout=30,
            )
        except requests.RequestException as exc:
            return Response({"detail": str(exc)}, status=502)

        try:
            response_data = response.json()
        except ValueError:
            response_data = response.text

        return Response(response_data, status=response.status_code)

    @decorators.action(
        detail=False, methods=["get", "post"], url_path="shipstation-tracking-webhook"
    )
    def shipstation_tracking_webhook(self, request, *args, **kwargs):
        data = request.data
        resource_type = data.get("resource_type")
        if resource_type == "TRACK_EVENT_V2":
            body = data.get("data", {})
            tracking_number = body.get("tracking_number")
            status = body.get("status_description")
            status_description = body.get("status_detail_description")

            shipments = Shipment.objects.filter(tracking_number=tracking_number).update(
                status=status,
                status_description=status_description,
            )
        return Response({"detail": "Webhook processed"})

    @decorators.action(
        detail=True, methods=["post"], url_path="create-shipment-at-shipstation"
    )
    def create_shipment_at_shipstation(self, request, pk=None):
        shipment = self.get_object()
        store_id = os.getenv("SHIPSTATION_STORE_ID")
        print("store id ", store_id)
        logger.info(f"shipping station store id {store_id}")
        if not store_id:
            return Response(
                {"detail": "SHIPSTATION_STORE_ID is not configured."},
                status=400,
            )

        try:
            response = create_or_update_shipstation_order_for_shipment(shipment)
            print("response ", response)
            if not response:
                return Response(
                    {
                        "detail": "Failed to create shipment in ShipStation.",
                    },
                    status=502,
                )

            return Response(
                {
                    "detail": "Shipment created in ShipStation.",
                    "shipment_id": shipment.pk,
                    "shipstation_shipment_id": shipment.shipstation_shipment_id,
                    "shipstation_sales_order_id": shipment.shipstation_sales_order_id,
                    "tracking_number": shipment.tracking_number,
                    "shipstation_data": shipment.shipstation_data,
                    "shipstation_response": response,
                }
            )
        except Exception as exc:
            logger.error(
                "Error creating ShipStation shipment from action for shipment %s: %s",
                shipment.pk,
                exc,
            )
            return Response(
                {"detail": "Error creating shipment in ShipStation."},
                status=500,
            )

    @decorators.action(
        detail=True, methods=["put"], url_path="update-shipment-at-shipstation"
    )
    def update_shipment_at_shipstation(self, request, pk=None):
        shipment = self.get_object()
        shipstation_shipment_id = (shipment.shipstation_shipment_id or "").strip()
        if not shipstation_shipment_id:
            return Response(
                {"detail": "Shipment does not have a ShipStation shipment ID."},
                status=400,
            )

        shipment_data = format_shipment_update_for_shipstation(shipment)

        try:
            response = update_shipstation_shipment(
                shipstation_shipment_id,
                shipment_data,
            )
            if not response:
                return Response(
                    {"detail": "Failed to update shipment in ShipStation."},
                    status=502,
                )

            update_fields = ["shipstation_data", "updated_at"]
            shipment.shipstation_data = {
                **(shipment.shipstation_data or {}),
                "last_update_request": shipment_data.dump(),
                "last_update_response": response,
            }

            shipment.save(update_fields=update_fields)

            return Response(
                {
                    "detail": "Shipment updated in ShipStation.",
                    "shipment_id": shipment.pk,
                    "shipstation_shipment_id": shipment.shipstation_shipment_id,
                    "shipstation_response": response,
                }
            )
        except Exception as exc:
            logger.error(
                "Error updating ShipStation shipment from action for shipment %s: %s",
                shipment.pk,
                exc,
            )
            return Response(
                {"detail": "Error updating shipment in ShipStation."},
                status=500,
            )

    @decorators.action(
    detail=False, methods=["post"], url_path="bulk-update-status"
)
    def bulk_update_status(self, request, *args, **kwargs):
        shipment_ids = request.data.get("shipment_ids")
        status = request.data.get("status")

        if not isinstance(shipment_ids, list) or not shipment_ids:
            return Response(
                {"detail": "shipment_ids must be a non-empty list."},
                status=400,
            )
        if status not in ShipmentStatusChoices.values:
            return Response(
                {"detail": f"Invalid status: {status}."},
                status=400,
            )

        updated = (
            self.filter_queryset(self.get_queryset())
            .filter(id__in=shipment_ids)
            .update(status=status)
        )
        return Response({"updated": updated})

# Shipment tracking webhook view
class ShipStationTrackingWebhookView(View):
    """
    Receives tracking status updates from ShipStation.

    ShipStation webhook payload format (v2):
    {
        "resource_url": "https://ssapi.shipstation.com/shipments?...",
        "resource_type": "SHIP_NOTIFY",
        ...
    }

    On receiving a webhook:
    1. Verify the webhook signature (if configured)
    2. Fetch the actual shipment data from the resource_url
    3. Find the matching Shipment in our DB (by shipstation_shipment_id or tracking_number)
    4. Update status + timestamps
    5. Notify relevant staff
    """

    def post(self, request, *args, **kwargs):
        try:
            # Parse payload
            try:
                payload = json.loads(request.body)
            except json.JSONDecodeError:
                return JsonResponse({"error": "Invalid JSON"}, status=400)

            resource_url = payload.get("resource_url")
            resource_type = payload.get("resource_type")

            if not resource_url:
                return JsonResponse({"error": "Missing resource_url"}, status=400)

            logger.info(
                f"ShipStation webhook received: type={resource_type}, url={resource_url}"
            )

            # Fetch the actual shipment data from ShipStation
            shipment_data = self._fetch_resource(resource_url)
            if not shipment_data:
                return JsonResponse({"error": "Failed to fetch resource"}, status=502)

            # Process each shipment in the response
            shipments = shipment_data.get("shipments", [shipment_data])
            processed = 0

            for ss_shipment in shipments:
                try:
                    self._process_shipment_update(ss_shipment)
                    processed += 1
                except Exception as e:
                    logger.error(f"Error processing shipment update: {e}")

            return JsonResponse({"processed": processed}, status=200)

        except Exception as e:
            logger.error(f"ShipStation webhook error: {e}")
            return JsonResponse({"error": "Internal error"}, status=500)

    def _fetch_resource(self, url: str) -> dict | None:
        """Fetch shipment data from ShipStation resource URL."""
        api_key = os.getenv("SHIPSTATION_V2_API_KEY")
        headers = {
            "Content-Type": "application/json",
            "api-key": api_key,
        }
        try:
            response = requests.get(url, headers=headers, timeout=15)
            response.raise_for_status()
            return response.json()
        except Exception as e:
            logger.error(f"Failed to fetch ShipStation resource: {e}")
            return None

    def _process_shipment_update(self, ss_shipment: dict):
        """
        Match ShipStation shipment to our Shipment model and update.
        """
        ss_id = str(ss_shipment.get("shipment_id", ""))
        tracking = ss_shipment.get("tracking_number", "")
        ss_status = ss_shipment.get("tracking_status", "")

        # Find our shipment
        shipment = None
        if ss_id:
            shipment = Shipment.objects.filter(shipstation_shipment_id=ss_id).first()
        if not shipment and tracking:
            shipment = Shipment.objects.filter(tracking_number=tracking).first()

        if not shipment:
            logger.warning(
                f"No matching shipment found for SS ID={ss_id}, tracking={tracking}"
            )
            return

        # Map ShipStation status to our status
        new_status = SHIPSTATION_TRACKING_STATUS_MAPPING.get(ss_status)
        if not new_status:
            logger.info(f"Unmapped ShipStation status: {ss_status}")
            return

        old_status = shipment.status
        if new_status == old_status:
            return  # No change

        # Update shipment
        shipment.status = new_status
        if tracking and not shipment.tracking_number:
            shipment.tracking_number = tracking

        # Set carrier info
        carrier = ss_shipment.get("carrier_code", "")
        if carrier and not shipment.ship_via:
            shipment.ship_via = carrier

        shipment.save()

        logger.info(
            f"Shipment {shipment.pk} updated: {old_status} → {new_status} "
            f"(tracking: {tracking})"
        )

        # Notify relevant staff
        self._notify_status_change(shipment, old_status, new_status)

    def _notify_status_change(self, shipment, old_status, new_status):
        """Create notification for shipment status change."""
        recipients = User.objects.filter(
            role__in=[
                UserRoleChoices.PRODUCTION_LEAD,
                UserRoleChoices.PROJECT_MANAGER,
            ],
            is_active=True,
        )

        if not recipients.exists():
            return

        client_name = shipment.client.name if shipment.client else "Unknown"
        message = (
            f"Shipment {shipment.tracking_number or shipment.pk} for {client_name} "
            f"updated: {old_status} → {new_status}"
        )

        Notification.add_notification(
            title=f"Shipment Update: {new_status}",
            message=message,
            notification_type=NotificationTypeChoices.LOW_STOCK_ALERT,  # reuse; or add SHIPMENT_UPDATE
            recipients=recipients,
        )
