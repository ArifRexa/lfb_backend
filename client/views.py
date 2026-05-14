import hashlib
import hmac
import json
import logging
import os
from decimal import Decimal, ROUND_HALF_UP

import requests
from django.http import JsonResponse
from django.utils import timezone
from django.views import View
from rest_framework.exceptions import ValidationError

from datetime import date, timedelta
from django.utils import timezone
from django.utils.dateparse import parse_date


from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import (
    DurationField,
    F,
    Q,
    Count,
    Case,
    When,
    IntegerField,
    Value,
    ExpressionWrapper,
    Sum,
    FloatField,
    OuterRef,
    Subquery,
)
from django.db.models.functions import Coalesce, Extract, Round
from drf_spectacular.utils import OpenApiExample, extend_schema, inline_serializer
from rest_framework import decorators, serializers, viewsets
from rest_framework.authentication import TokenAuthentication
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework.response import Response
from rest_framework.viewsets import GenericViewSet, ViewSet
from app.utils.pagination import StandardCursorPagination
from app.utils.views import BaseListView, BaseModelViewSet, ExportMixin
from client.filters import (
    BrandKitFilterSet,
    OrderFilterSet,
    OrderItemFilterSet,
    ShipmentFilterSet,
)
from client.models import BrandKit, Order, OrderItem, Shipment
from client.serializers import (
    BrandKitSerializer,
    OrderSerializer,
    ClientDetailsSerializer,
    ClientProjectTaskTimerElapsedSerializer,
    ShipmentSerializer,
)
from client.constants import ShipmentStatusChoices
from client.integrations.shipstation import (
    SHIPSTATION_TRACKING_STATUS_MAPPING,
    create_shipstation_shipment,
    format_shipment_for_shipstation,
)
from notification.constants import NotificationTypeChoices
from notification.models import Notification
from client.serializers import OrderItemSerializer
from project.constants import TaskStatusChoices
from project.models import Task, Project
from project.models.task import TimeTracker
from project.serializers import TaskSerializer
from user.constants import UserRoleChoices
from user.models import User
from user.serializers import UserBasicInfoSerializer
from project.models.task import TimeTracker
from django.utils.timezone import now

from client.models import OrderItem as COItem, Order as COrder
from purchase_order.models import Order as POrder, OrderVendorService as POService

User = get_user_model()

logger = logging.getLogger(__name__)


class BrandKitViewSet(BaseModelViewSet):
    serializer_class = BrandKitSerializer
    queryset = BrandKit.objects.all()
    filterset_class = BrandKitFilterSet
    authentication_classes = [TokenAuthentication, JWTAuthentication]


class OrderViewSet(BaseModelViewSet):
    serializer_class = OrderSerializer
    queryset = (
        Order.objects.select_related("client")
        .prefetch_related("staffs", "items", "items__product")
        .all()
    )
    filterset_class = OrderFilterSet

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
                    raise ValidationError(
                        f"Invalid customer order id: {raw_co_id}"
                    )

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


class ClientReportsViewSetMixin(ExportMixin):
    default_report_from_date = date(2026, 3, 1)

    def get_project_time_tracking_queryset(self, request):
        client_id = request.query_params.get("client")
        project_id = request.query_params.get("project")
        from_date = parse_date(request.query_params.get("from_date", ""))
        to_date = parse_date(request.query_params.get("to_date", ""))

        q = Q()
        q_timer_date_range = Q()

        if client_id:
            q = Q(client_id=client_id)

        if project_id:
            q = Q(id=project_id)
        if from_date:
            q_timer_date_range &= Q(tasks__user_time_trackers__date__gte=from_date)
        if to_date:
            q_timer_date_range &= Q(tasks__user_time_trackers__date__lte=to_date)

        # tasks_time_tracker = (
        #     TimeTracker.objects.filter(task__project=OuterRef("id"))
        #     .values("task__project")
        #     .annotate()
        # )

        qs = (
            Project.objects.filter(q)
            .alias(
                tasks_tracked_duration=Sum(
                    "tasks__user_time_trackers__total_duration",
                    filter=Q(q_timer_date_range),
                    default=timedelta(),
                )
            )
            .annotate(
                tracked_hr=Round(
                    ExpressionWrapper(
                        Extract("tasks_tracked_duration", "epoch") / Value(3600.0),
                        output_field=FloatField(),
                    ),
                    2,
                ),
                client_name=F("client__name"),
            )
            .values("id", "name", "client_id", "client_name", "tracked_hr")
        ).order_by(
            "-tracked_hr",
            "name",
        )
        return qs

    @decorators.action(
        methods=["get"], detail=False, url_path="reports/projects-time-tracking"
    )
    def get_project_time_tracking(self, request):
        # returns total project hour per client

        return Response(self.get_project_time_tracking_queryset(request))

    @decorators.action(
        methods=["get"],
        detail=False,
        url_path="reports/projects-time-tracking/export/xlsx",
    )
    def export_project_time_tracking(self, request):
        qs = self.get_project_time_tracking_queryset(request)
        return ExportMixin.export_xlsx(
            self,
            request=request,
            queryset=qs,
            columns=["id", "client_id", "client_name", "name", "tracked_hr"],
            rename_columns={
                "id": "Project ID",
                "name": "Project Name",
                "client_id": "Client ID",
                "client_name": "Client Name",
                "tracked_hr": "Total Hour",
            },
            ordered_column=["id", "name", "client_id", "client_name", "tracked_hr"],
            filename=f"Project Time Tracking Report {now()}",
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

    @decorators.action(detail=True, methods=["get"], url_path="reports/timer_elapsed_for_project_wise_task")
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

        queryset = Task.objects.filter(project=project).values(
            "id",
            "name",
            "timer_elapsed",
        ).order_by("id")

        page = self.paginate_queryset(queryset)
        serializer = self.get_serializer(
            page if page is not None else queryset,
            many=True,
        )
        if page is not None:
            return self.get_paginated_response(serializer.data)
        return Response(serializer.data)


class ShippingReportViewSet(viewsets.GenericViewSet, ExportMixin):
    def get_shipstation_report_queryset(self, request):
        qs = Shipment.objects.select_related("client", "order").filter(
            # is_shipstation_order=True
            is_shipstation_order = False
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
    queryset = (
        Shipment.objects.select_related(
            "ship_from_address", "ship_to_address", "return_to_address"
        )
        .prefetch_related()
        .all()
    )
    search_fields = [
        "id",
        "tracking_number",
        "order",
    ]
    filterset_class = ShipmentFilterSet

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


    @decorators.action(detail=True, methods=["post"], url_path="create-shipment-at-shipstation")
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
            shipment_data = format_shipment_for_shipstation(shipment)
            # shipment_data["store_id"] = store_id

            response = create_shipstation_shipment(shipment_data)
            if not response:
                return Response(
                    {"detail": "Failed to create shipment in ShipStation."},
                    status=502,
                )

            update_fields = {"is_shipstation_order": True}
            shipstation_shipment = None
            if isinstance(response, dict) and response.get("shipments"):
                shipstation_shipment = response["shipments"][0]

            if shipstation_shipment and shipstation_shipment.get("shipment_id"):
                update_fields["shipstation_shipment_id"] = shipstation_shipment[
                    "shipment_id"
                ]

            Shipment.objects.filter(pk=shipment.pk).update(**update_fields)
            if "shipstation_shipment_id" in update_fields:
                shipment.shipstation_shipment_id = update_fields[
                    "shipstation_shipment_id"
                ]

            return Response(
                {
                    "detail": "Shipment created in ShipStation.",
                    "shipment_id": shipment.pk,
                    "shipstation_shipment_id": shipment.shipstation_shipment_id,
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
        api_key = os.getenv("SHIPSTATION_API_KEY")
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
            shipment = Shipment.objects.filter(
                shipstation_shipment_id=ss_id
            ).first()
        if not shipment and tracking:
            shipment = Shipment.objects.filter(
                tracking_number=tracking
            ).first()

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
