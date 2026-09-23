import json
import logging
import os
from itertools import groupby

import requests
from django.db.models import (
    CharField,
    F,
    Q,
    Value,
)
from django.db.models.fields.json import KeyTextTransform
from django.db.models.functions import (
    Coalesce,
    NullIf,
)
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.utils.decorators import method_decorator
from django.utils.timezone import now
from django.views.decorators.cache import cache_page
from environs import Env
from rest_framework import decorators, viewsets
from rest_framework.response import Response

from app.utils.filters import client_company_audience_lookups
from app.utils.pagination import DummyPagination
from app.utils.views import BaseModelViewSet, ExportMixin
from client.constants import ShipmentStatusChoices
from client.filters import (
    ShipmentFilterSet,
)
from client.integrations.shipstation import (
    ShipstationWebhook,
    create_or_update_shipstation_order_for_shipment,
    format_shipment_update_for_shipstation,
    get_shipstation_carriers,
    list_shipstation_stores,
    update_shipstation_shipment,
)
from client.models import Shipment
from client.serializers import ShipmentSerializer
from client.serializers.shipment import ListShipmentSerializer
from user.models import Address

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


class ShipmentViewSet(BaseModelViewSet, ExportMixin):
    serializer_class = ShipmentSerializer

    ordering = ["-created_at"]
    queryset = (
        Shipment.objects.with_items()
        .select_related(
            "order",
            # "task",
            # "task__project",
            "ship_from_address",
            "ship_to_address",
            "return_to_address",
        )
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

    @decorators.action(detail=False, methods=["get"], url_path="export/xlsx")
    def export_xlsx(self, request):
        return super().export_xlsx(
            request,
            queryset=self.filter_queryset(self.get_queryset()),
            columns=[
                "id",
                "code",
                "tracking_number",
                "tracking_url",
                "status",
                "ship_via",
                "client__name",
                "order__code",
                "order_date",
                "created_at",
                "subtotal",
                "tax_amount",
                "shipping_amount",
                "amount",
                "amount_paid",
            ],
            rename_columns={
                "id": "ID",
                "code": "Code",
                "tracking_number": "Tracking Number",
                "tracking_url": "Tracking URL",
                "status": "Status",
                "ship_via": "Ship Via",
                "client__name": "Client",
                "order__code": "Order",
                "order_date": "Order Date",
                "created_at": "Created At",
                "subtotal": "Subtotal",
                "tax_amount": "Tax Amount",
                "shipping_amount": "Shipping Amount",
                "amount": "Total Amount",
                "amount_paid": "Amount Paid",
            },
            ordered_column=[
                "id",
                "code",
                "tracking_number",
                "tracking_url",
                "status",
                "ship_via",
                "client__name",
                "order__code",
                "order_date",
                "created_at",
                "subtotal",
                "tax_amount",
                "shipping_amount",
                "amount",
                "amount_paid",
            ],
            filename=f"Shipments {timezone.now()}",
        )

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
        detail=False,
        methods=["get", "post"],
        url_path="callback/shipstation",
        authentication_classes=[],
        permission_classes=[],
    )
    def listen_shipstation_callback(self, request, *args, **kwargs):
        data = request.data
        resource_type = data.get("resource_type")
        with open(".temp/shipstation_callback.json", "w") as f:
            json.dump(data, f)

        callback_func_mapping = {
            "SHIPMENT_CREATED_V2": ShipstationWebhook.handle_shipment_created_v2,
            "TRACK_EVENT_V2": ShipstationWebhook.handle_track_event_v2,
        }

        callback_func = callback_func_mapping.get(resource_type)
        if not callback_func:
            return Response(
                {"detail": f"Invalid resource type: {resource_type}."},
                status=400,
            )
        callback_func(data)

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

    @decorators.action(detail=False, methods=["post"], url_path="bulk-update-status")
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

    @decorators.action(
        detail=False,
        methods=["get"],
        url_path="list-shipstation-stores",
        pagination_class=DummyPagination,
    )
    def list_shipstation_stores(self, request, *args, **kwargs):
        response = list_shipstation_stores()
        return self.get_paginated_response(response)


class ShippingReportViewSet(viewsets.GenericViewSet, ExportMixin):
    def get_queryset(self):
        request = self.request
        qs = Shipment.objects.annotate(
            deviation=F("shipping_amount_override") - F("shipping_amount"),
            recipient=Coalesce(
                NullIf(KeyTextTransform("name", "end_customer_address"), Value("")),
                F("ship_to_address__name"),
                output_field=CharField(),
            ),
        ).all()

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

    SHIPMENT_REPORT_VALUE_FIELDS = [
        "id",
        "tracking_number",
        "shipstation_shipment_id",
        "tracking_url",
        "status",
        "status_description",
        "client_id",
        "client__name",
        "order__code",
        "recipient",
        "ship_via",
        "service",
        "zone",
        "total_weight",
        "amount",
        "subtotal",
        "shipping_amount",
        "shipping_amount_override",
        "tax_amount",
        "deviation",
        "created_at",
        "placed_at",
        "delivered_at",
    ]
    SHIPMENT_REPORT_EXPORT_COLUMNS = [
        "id",
        "shipstation_shipment_id",
        "tracking_number",
        "tracking_url",
        "status",
        "status_description",
        "client_id",
        "client__name",
        "order__code",
        "recipient",
        "ship_via",
        "service",
        "zone",
        "total_weight",
        "subtotal",
        "tax_amount",
        "shipping_amount",
        "shipping_amount_override",
        "deviation",
        "amount",
        "placed_at",
        "delivered_at",
        "created_at",
    ]
    SHIPMENT_REPORT_RENAME_COLUMNS = {
        "id": "Shipment ID",
        "shipstation_shipment_id": "ShipStation Shipment ID",
        "tracking_number": "Tracking Number",
        "tracking_url": "Tracking URL",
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
        "total_weight": "Total Weight",
        "amount": "Total Amount",
        "subtotal": "Subtotal",
        "tax_amount": "Tax Amount",
        "shipping_amount": "Shipping Amount",
        "shipping_amount_override": "Shipping Amount Override",
        "deviation": "Deviation",
        "created_at": "Created At",
        "placed_at": "Placed At",
        "delivered_at": "Delivered At",
    }
    SHIPMENT_REPORT_CURRENCY_COLUMNS = [
        "subtotal",
        "tax_amount",
        "shipping_amount",
        "shipping_amount_override",
        "deviation",
        "amount",
    ]
    SHIPMENT_REPORT_SUM_AGGREGATIONS = {
        "total_weight": "sum",
        "subtotal": "sum",
        "tax_amount": "sum",
        "shipping_amount": "sum",
        "shipping_amount_override": "sum",
        "deviation": "sum",
        "amount": "sum",
    }

    @staticmethod
    def _sum_shipment_report_totals(rows):
        totals = {}
        for field in ShippingReportViewSet.SHIPMENT_REPORT_SUM_AGGREGATIONS:
            values = [row.get(field) for row in rows if row.get(field) is not None]
            totals[field] = sum(values) if values else None
        return totals

    def _shipment_report_values_qs(self):
        return self.get_queryset().values(*self.SHIPMENT_REPORT_VALUE_FIELDS)

    @decorators.action(methods=["get"], detail=False, url_path="reports/shipments")
    def get_shipstation_shipments(self, request):
        qs = list(self._shipment_report_values_qs())
        return Response(qs)

    @decorators.action(
        methods=["get"],
        detail=False,
        url_path="reports/shipments/export/xlsx",
    )
    def export_shipstation_shipments(self, request):
        qs = self._shipment_report_values_qs()
        return ExportMixin.export_xlsx(
            self,
            request=request,
            queryset=qs,
            columns=self.SHIPMENT_REPORT_EXPORT_COLUMNS,
            rename_columns=self.SHIPMENT_REPORT_RENAME_COLUMNS,
            ordered_column=self.SHIPMENT_REPORT_EXPORT_COLUMNS,
            currency_columns=self.SHIPMENT_REPORT_CURRENCY_COLUMNS,
            summary_aggregations=self.SHIPMENT_REPORT_SUM_AGGREGATIONS,
            summary_label="Total",
            summary_label_column="id",
            filename=f"Shipment Report {now().date()}",
        )

    @decorators.action(
        methods=["get"],
        detail=False,
        url_path="reports/shipments/by-client",
    )
    def get_shipstation_shipments_by_client(self, request):
        rows = list(self._shipment_report_values_qs().order_by("client__name", "id"))
        results = []
        for key, group in groupby(
            rows, key=lambda row: (row.get("client_id"), row.get("client__name"))
        ):
            shipments = list(group)
            client_id, client_name = key
            results.append(
                {
                    "client_id": client_id,
                    "client_name": client_name,
                    "shipments": shipments,
                    "totals": self._sum_shipment_report_totals(shipments),
                }
            )
        return Response(
            {
                "results": results,
                "totals": self._sum_shipment_report_totals(rows),
            }
        )

    @decorators.action(
        methods=["get"],
        detail=False,
        url_path="reports/shipments/by-client/export/xlsx",
    )
    def export_shipstation_shipments_by_client(self, request):
        qs = self._shipment_report_values_qs().order_by("client__name", "id")
        body_columns = [
            col
            for col in self.SHIPMENT_REPORT_EXPORT_COLUMNS
            if col not in ("client_id", "client__name")
        ]
        return ExportMixin.export_xlsx_sectioned(
            self,
            request=request,
            queryset=qs,
            columns=body_columns,
            rename_columns=self.SHIPMENT_REPORT_RENAME_COLUMNS,
            ordered_column=body_columns,
            currency_columns=self.SHIPMENT_REPORT_CURRENCY_COLUMNS,
            group_by_column="client__name",
            group_summary_aggregations=self.SHIPMENT_REPORT_SUM_AGGREGATIONS,
            summary_aggregations=self.SHIPMENT_REPORT_SUM_AGGREGATIONS,
            title="Shipment Report",
            from_date=parse_date(request.query_params.get("from_date", "")),
            to_date=parse_date(request.query_params.get("to_date", "")),
            filename=f"Shipment Report by Client {now().date()}",
        )
