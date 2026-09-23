import io
import json
import logging
import os
import re
from calendar import month_abbr, month_name, monthrange
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal
from urllib.parse import urljoin

from django.contrib.postgres.aggregates import ArrayAgg, JSONBAgg
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.db.models.functions import TruncMonth, TruncDay, TruncQuarter
from datetime import date


from django.db import transaction
from django.db.models import (
    Case,
    CharField,
    Count,
    DateField,
    DateTimeField,
    DecimalField,
    ExpressionWrapper,
    F,
    FilteredRelation,
    FloatField,
    Func,
    IntegerField,
    OuterRef,
    Prefetch,
    Q,
    QuerySet,
    Subquery,
    Sum,
    Value,
    When,
)
from django.db.models.functions import (
    Cast,
    Coalesce,
    Concat,
    Extract,
    JSONObject,
    LPad,
    Round,
)
from django.http import HttpResponse
from django.shortcuts import redirect
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from openpyxl.styles import Alignment, Font
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.table import Table, TableStyleInfo
from quickbooks.exceptions import QuickbooksException
from rest_framework import decorators, generics, parsers, request, response, status, viewsets
from rest_framework.exceptions import ValidationError
from rest_framework.parsers import JSONParser
from rest_framework.response import Response
from styleframe import StyleFrame

from ai_agents.services.general_invoice_extractor import GeneralInvoiceExtractionService
from app.utils import format_money
from app.utils.filters import client_company_audience_lookups
from app.utils.mixins.idempotency import IdempotencyMixin, idempotent
from app.utils.pagination import (
    DummyPagination,
    StandardPagination,
)
from app.utils.parsers import CloudEventsJSONParser
from app.utils.views import BaseListView, BaseModelViewSet, ExportMixin
from billing.constants import BillStatusChoices
from billing.filters import (
    BillableProjectFilterSet,
    BillableTaskFilterSet,
    InvoiceAssetFilterSet,
    InvoiceFilterSet,
    PayableBillFilterSet,
)
from billing.integrations.quickbooks import (
    attach_invoice_assets_to_qbo,
    authorize_user,
    create_qbo_bill,
    create_qbo_invoice,
    execute_qbo_webhook_signal,
    get_authorization_url,
    get_qbo_client,
    get_qbo_invoice,
    handle_qbo_auth_failure,
)
from billing.models import (
    Invoice,
    InvoiceAsset,
    InvoicePayment,
    InvoiceProductLineItem,
    PayableBill,
    QBOWebhookLog,
)
from billing.serializers import (
    AuditCOItemSerializer,
    BillableOrderItemSerializer,
    BillableProjectSerializer,
    InvoiceAssetSerializer,
    InvoiceListSerializer,
    InvoicePaymentSerializer,
    InvoiceSerializer,
    InvoiceUpdateStatusSerializer,
    PayableBillSerializer,
    POItemServiceLinkSerializer,
)
from client.models import OrderItem
from project.constants import ProjectProposalStatusChoices, ProjectStatusChoices
from project.models import Project
from project.models.task import Task, TimeTracker
from project.pdf_branding import (
    LFB_COMPANY_ADDRESS,
    LFB_COMPANY_EMAIL,
    LFB_COMPANY_NAME,
    LFB_COMPANY_PHONE,
    LFB_COMPANY_WEBSITE,
    format_lfb_readable_datetime,
    lfb_logo_data_uri,
)
from purchase_order.constants import VendorTypeChoices
from purchase_order.models import (
    Order as POOrder,
)
from purchase_order.models import (
    OrderItem as POItem,
)
from purchase_order.models import (
    OrderItem as PurchaseOrderItem,
)
from purchase_order.models import (
    OrderVendorService,
)
from purchase_order.views.order import OrderVendorServiceSerializer
from user.constants import UserRoleChoices
from user.models import ClientUser, User

INVOICE_REPORT_EXPORT_COLUMNS = [
    "client_id",
    "client_name",
    "bill_id",
    "bill_code",
    "bill_name",
    "status",
    "subtotal",
    "tax_type",
    "tax_value",
    "taxable_amount",
    "tax_total",
    "discount_type",
    "discount_value",
    "discount_total",
    "total_amount",
    "bill_date",
    "due_date",
    "is_mailed",
    "mailed_at",
    "draft_at",
    "approved_at",
    "sent_at",
    "paid_at",
    "deposited_at",
    "cancelled_at",
    "source",
    "qbo_id",
    "project_id",
    "project_code",
    "project_name",
    "order_id",
    "order_code",
    "invoice_month",
    "invoice_week",
    "invoice_year",
    "created_at",
    "updated_at",
    "notes",
]

INVOICE_REPORT_EXPORT_RENAME_COLUMNS = {
    "client_id": "Client ID",
    "client_name": "Client Name",
    "bill_id": "Bill ID",
    "bill_code": "Bill Code",
    "bill_name": "Bill Name",
    "status": "Status",
    "subtotal": "Subtotal",
    "tax_type": "Tax Type",
    "tax_value": "Tax Value",
    "taxable_amount": "Taxable Amount",
    "tax_total": "Tax Total",
    "discount_type": "Discount Type",
    "discount_value": "Discount Value",
    "discount_total": "Discount Total",
    "total_amount": "Total Amount",
    "bill_date": "Bill Date",
    "due_date": "Due Date",
    "is_mailed": "Mailed",
    "mailed_at": "Mailed At",
    "draft_at": "Draft At",
    "approved_at": "Approved At",
    "sent_at": "Sent At",
    "paid_at": "Paid At",
    "deposited_at": "Deposited At",
    "cancelled_at": "Cancelled At",
    "source": "Source",
    "qbo_id": "QBO ID",
    "project_id": "Project ID",
    "project_code": "Project Code",
    "project_name": "Project Name",
    "order_id": "Order ID",
    "order_code": "Order Code",
    "invoice_month": "Invoice Month",
    "invoice_week": "Invoice Week",
    "invoice_year": "Invoice Year",
    "created_at": "Created At",
    "updated_at": "Updated At",
    "notes": "Notes",
}

INVOICE_REPORT_PDF_HEADERS = [
    "Bill Code",
    "Client Name",
    "Status",
    "Bill Date",
    "Due Date",
    "Subtotal",
    "Tax",
    "Discount",
    "Total",
]

INVOICE_REPORT_PDF_COLUMN_WIDTHS = [
    "10%",
    "18%",
    "8%",
    "9%",
    "9%",
    "11%",
    "11%",
    "12%",
    "12%",
]

SALES_REPORT_PDF_HEADERS = [
    "Week",
    "Month",
    "Year",
    "Client Name",
    "Invoices",
    "Total",
    "Items",
]

SALES_REPORT_PDF_COLUMN_WIDTHS = [
    "7%",
    "8%",
    "8%",
    "22%",
    "8%",
    "12%",
    "35%",
]

SALES_REPORT_CURRENCY_FORMAT = "$#,##0.00"

SALES_REPORT_TABLE_STYLE = TableStyleInfo(
    name="TableStyleMedium2",
    showFirstColumn=False,
    showLastColumn=False,
    showRowStripes=True,
    showColumnStripes=False,
)

# Supported file extensions for invoice extraction
SUPPORTED_INVOICE_EXTENSIONS = {
    ".pdf",
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".gif",
    ".bmp",
}

QBO_EXPENSE_ACCOUNTS_CACHE_TIMEOUT_SECONDS = 60 * 60 * 24


def get_next_page_url(request):
    frontend_url = os.getenv("FRONTEND_URL", "http://localhost:5173")
    candidate = (
        request.data.get("next")
        or request.query_params.get("next")
        or request.query_params.get("state")
        or request.META.get("HTTP_REFERER")
    )
    if not candidate:
        return frontend_url
    if not (candidate.startswith("http://") or candidate.startswith("https://")):
        candidate = urljoin(f"{frontend_url.rstrip('/')}/", candidate.lstrip("/"))

    # Keep a normalized full referrer URL available for current request flow.
    request.META["HTTP_REFERER"] = candidate
    return candidate


class BillableProjectViewSet(BaseModelViewSet):
    billing_type_amount_calculator = {
        "retainer": Coalesce(F("billing_amount"), F("client__retainer_amount")),
        "adhoc": Coalesce(
            F("billing_amount"),
            Sum(
                F("customer_orders__items__unit_cost")
                * F("customer_orders__items__delivered_quantity")
            ),
        ),
        "proposal": Coalesce(
            F("billing_amount"),
            Case(
                When(
                    Q(proposal__status=ProjectProposalStatusChoices.APPROVED),
                    then=F("proposal__est_price"),
                ),
                default=Decimal(0),
            ),
        ),
    }
    queryset = (
        Project.objects.exclude(
            client__isnull=True
        )  # ignoring the projects that don't have client
        .select_related("client", "proposal")
        .annotate(
            computed_billing_type=Coalesce(
                F("billing_type"), F("client__billing_type")
            ),
            computed_billing_amount=Case(
                When(
                    computed_billing_type="retainer",
                    then=billing_type_amount_calculator["retainer"],
                ),
                When(
                    computed_billing_type="adhoc",
                    then=billing_type_amount_calculator["adhoc"],
                ),
                When(
                    computed_billing_type="proposal",
                    then=billing_type_amount_calculator["proposal"],
                ),
            ),
        )
    )
    filterset_class = BillableProjectFilterSet
    serializer_class = BillableProjectSerializer
    http_method_names = ["get"]


class PayableBillViewSet(BaseModelViewSet):
    queryset = PayableBill.objects.all()
    serializer_class = PayableBillSerializer
    filterset_class = PayableBillFilterSet

    @decorators.action(
        methods=["post"],
        detail=True,
        url_path="approve",
        url_name="approve",
    )
    def approve(self, request, pk=None):
        """Add approved payables to quickbooks as bills"""
        payable_bill: PayableBill = self.get_object()
        if payable_bill.status == BillStatusChoices.APPROVED:
            raise ValidationError("Bill is already approved")
        qb_client = get_qbo_client()
        if not qb_client:
            next_url = get_next_page_url(self.request)
            return response.Response(
                {
                    "url": get_authorization_url(next_url=next_url),
                    "message": "QBO Authorization Needed",
                },
                status=status.HTTP_307_TEMPORARY_REDIRECT,
            )
        try:
            with transaction.atomic():
                qbo_bill = create_qbo_bill(
                    qb_client=qb_client,
                    payable_bill=payable_bill,
                    expense_account_id=request.query_params.get("expense_account_id"),
                )
                payable_bill.qbo_id = qbo_bill.Id
                payable_bill.status = BillStatusChoices.APPROVED
                payable_bill.approved_at = timezone.now()
                payable_bill.save()
            return response.Response(
                {
                    "message": "Payable Bills approved and saved in quickbooks",
                },
                status=status.HTTP_200_OK,
            )
        except QuickbooksException as exc:
            if handle_qbo_auth_failure(exc):
                next_url = get_next_page_url(self.request)
                return response.Response(
                    {
                        "url": get_authorization_url(next_url=next_url),
                        "message": "QBO session expired. Please re-authorize.",
                    },
                    status=status.HTTP_307_TEMPORARY_REDIRECT,
                )
            raise ValidationError(f"QuickBooks sync failed for payables : {str(exc)}")

    @decorators.action(
        methods=["get"],
        detail=False,
        url_path="get_expense_accounts",
        url_name="get_expense_accounts",
    )
    def get_expense_accounts(self, request, pk=None):
        cache_key = "billing:qbo:expense_accounts"
        cached_accounts = cache.get(cache_key)
        if cached_accounts is not None:
            return response.Response(cached_accounts, status=status.HTTP_200_OK)

        qb_client = get_qbo_client()
        if not qb_client:
            next_url = get_next_page_url(self.request)
            return response.Response(
                {
                    "url": get_authorization_url(next_url=next_url),
                    "message": "QBO Authorization Needed",
                },
                status=status.HTTP_307_TEMPORARY_REDIRECT,
            )
        try:
            expense_accounts = Account.query(
                "SELECT * FROM Account WHERE AccountType = 'Expense'",
                qb=qb_client,
            )
            serialized_accounts = [
                {
                    "id": account.Id,
                    "name": account.Name,
                    "fully_qualified_name": getattr(account, "FullyQualifiedName", ""),
                    "account_type": getattr(account, "AccountType", ""),
                    "account_sub_type": getattr(account, "AccountSubType", ""),
                    "classification": getattr(account, "Classification", ""),
                    "active": getattr(account, "Active", True),
                }
                for account in expense_accounts
            ]
            cache.set(
                cache_key,
                serialized_accounts,
                timeout=QBO_EXPENSE_ACCOUNTS_CACHE_TIMEOUT_SECONDS,
            )
            return response.Response(serialized_accounts, status=status.HTTP_200_OK)
        except QuickbooksException as exc:
            if handle_qbo_auth_failure(exc):
                next_url = get_next_page_url(self.request)
                return response.Response(
                    {
                        "url": get_authorization_url(next_url=next_url),
                        "message": "QBO session expired. Please re-authorize.",
                    },
                    status=status.HTTP_307_TEMPORARY_REDIRECT,
                )
            raise ValidationError(
                f"QuickBooks sync failed while fetching accounts : {str(exc)}"
            )


class InvoiceViewSet(IdempotencyMixin, BaseModelViewSet, ExportMixin):
    queryset = Invoice.objects.all().annotate(
        amount_paid=Sum("payments__amount"),
        search_code=Concat(
            Value("INV-"),
            LPad(Cast("id", CharField()), 5, Value("0")),
        ),
    )
    search_fields = [
        "client__name",
        "client__email",
        "client__code",
        "project__name",
        "project__code",
        "search_code",
    ]
    filterset_class = InvoiceFilterSet
    ordering_fields = [
        "id",
        "name",
        "client__name",
        "total_amount",
        "bill_date",
        "status",
        "due_date",
        "created_at",
    ]
    ordering_field_map = {
        "code": "id",
        "client": "client__name",
    }
    action_serializers = {
        "list": InvoiceListSerializer,
        "cross_due_date": InvoiceListSerializer,
        "get_project_co_items": BillableOrderItemSerializer,
        "cl_payments": InvoicePaymentSerializer,  # create/list payments
        "update_status": InvoiceUpdateStatusSerializer,
        "clients_portal_invoices": InvoiceListSerializer,
    }
    serializer_class = InvoiceSerializer
    idempotent_actions = ["create"]  # only create action is idempotent.
    audience_lookups = client_company_audience_lookups("client")

    def get_queryset(self):
        qs = super().get_queryset()
        if self.action == "clients_portal_invoices":
            company = self.request.query_params.get("company")
            if not company:
                company = self.request.user.company 
            qs = qs.filter(
                status__in=[BillStatusChoices.SENT, BillStatusChoices.PAID],
                client__company=company
            )

        if self.action not in ["list", "cross_due_date", "export_xlsx","clients_portal_invoices"]:
            return qs.prefetch_related(
                "task_lines",
                "project_tracker_lines",
                "vendor_service_lines",
                "additional_fee_lines",
                Prefetch(
                    "product_lines",
                    queryset=InvoiceProductLineItem.objects.filter(
                        parent__isnull=True
                    ).prefetch_related("sub_lines"),
                ),
            )
        return qs


    @decorators.action(
    methods=["get"],
    detail=False,
    url_path="clients-portal-invoices",
)
    def clients_portal_invoices(self, request, *args, **kwargs):
        return self.list(request, *args, **kwargs)

    @decorators.action(detail=False, methods=["get"], url_path="export/xlsx")
    def export_xlsx(self, request):
        return super().export_xlsx(
            request,
            queryset=self.filter_queryset(self.get_queryset()),
            columns=[
                "id",
                "search_code",
                "name",
                "client__name",
                "project__name",
                "status",
                "bill_date",
                "due_date",
                "subtotal",
                "tax_total",
                "discount_total",
                "total_amount",
                "amount_paid",
                "is_mailed",
                "created_at",
                "updated_at",
            ],
            rename_columns={
                "id": "ID",
                "search_code": "Code",
                "name": "Invoice Name",
                "client__name": "Client",
                "project__name": "Project",
                "status": "Status",
                "bill_date": "Bill Date",
                "due_date": "Due Date",
                "subtotal": "Subtotal",
                "tax_total": "Tax Total",
                "discount_total": "Discount Total",
                "total_amount": "Total Amount",
                "amount_paid": "Amount Paid",
                "is_mailed": "Mailed",
                "created_at": "Created At",
                "updated_at": "Updated At",
            },
            ordered_column=[
                "id",
                "search_code",
                "name",
                "client__name",
                "project__name",
                "status",
                "bill_date",
                "due_date",
                "total_amount",
            ],
            filename=f"Invoices {timezone.now()}",
        )

    @decorators.action(
        methods=["get"],
        detail=False,
        url_path="cross-due-date",
        pagination_class=DummyPagination,
    )
    def cross_due_date(self, request, *args, **kwargs):
        today = timezone.localdate()
        base_queryset = InvoiceFilterSet(
            request.query_params,
            queryset=self.filter_queryset(self.get_queryset()),
        ).qs
        total_invoices_amount = base_queryset.aggregate(
            total=Coalesce(Sum("total_amount"), Decimal("0.00"))
        )["total"]
        recent_paid_invoice_ids = (
            base_queryset.filter(paid_at__isnull=False)
            .order_by("-paid_at", "-id")
            .values("id")[:4]
        )
        fields = [
            "id",
            "record_type",
            "name",
            "code",
            "portal_status",
            "total_amount",
            "amount_paid",
            "due_date",
            "bill_date",
            "created_at",
            "updated_at",
        ]
        queryset = (
            base_queryset.filter(
                Q(paid_at__isnull=True) | Q(id__in=Subquery(recent_paid_invoice_ids))
            )
            .annotate(
                record_type=Value("invoice", output_field=CharField()),
                code=Concat(
                    Value("INV-"),
                    LPad(Cast("id", CharField()), 5, Value("0")),
                    output_field=CharField(),
                ),
                portal_status=Case(
                    When(paid_at__isnull=False, then=Value("paid")),
                    When(due_date__lt=today, then=Value("overdue")),
                    default=Value("due"),
                    output_field=CharField(),
                ),
                status_priority=Case(
                    When(paid_at__isnull=False, then=Value(3)),
                    When(due_date__lt=today, then=Value(1)),
                    default=Value(2),
                    output_field=IntegerField(),
                ),
                sort_due_date=Case(
                    When(paid_at__isnull=True, then=F("due_date")),
                    default=Value(None),
                    output_field=DateField(),
                ),
                sort_paid_at=Case(
                    When(paid_at__isnull=False, then=F("paid_at")),
                    default=Value(None),
                    output_field=DateTimeField(),
                ),
            )
            .order_by()
            .order_by(
                "status_priority",
                F("sort_due_date").asc(nulls_last=True),
                F("sort_paid_at").desc(nulls_last=True),
                "id",
            )
            .values(*fields)
        )
        page = list(self.paginate_queryset(queryset))
        for item in page:
            item["status"] = item.pop("portal_status")
        paginated_response = self.get_paginated_response(page)
        paginated_response.data["total_invoices_amount"] = total_invoices_amount
        paginated_response.data.move_to_end("results")
        return paginated_response

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="project",
                description="Project ID to fetch billable order items",
                required=True,
                type=OpenApiTypes.INT,
                location=OpenApiParameter.QUERY,
            )
        ],
    )
    @decorators.action(
        methods=["get"],
        url_path="billable-order-items",
        detail=False,
        pagination_class=None,
    )
    def get_project_co_items(self, request, *args, **kwargs):
        project_id = request.query_params.get("project")
        if not project_id:
            raise ValidationError("'project' missing in query params")
        qs = (
            OrderItem.objects.select_related(
                "product",
                "product__parent",
            )
            # .prefetch_related(
            #     Prefetch(
            #         "purchase_order_items",
            #         queryset=PurchaseOrderItem.objects.filter(
            #             order__vendor__vendor_type=VendorTypeChoices.PRODUCT
            #         ),
            #     )
            # )
            .filter(order__project=project_id)
            .order_by("id")
        )
        serializer = self.get_serializer(qs, many=True)

        grouped_products = {}
        for item in serializer.data:
            variant_product = item.get("product") or {}
            parent_product = variant_product.get("parent") or variant_product

            product_id = parent_product.get("id")
            if product_id not in grouped_products:
                grouped_products[product_id] = {
                    "product": {
                        "id": parent_product.get("id"),
                        "name": parent_product.get("name"),
                    },
                    "variants": {},
                }

            variants = grouped_products[product_id]["variants"]
            variant_id = variant_product.get("id")
            if variant_id not in variants:
                variants[variant_id] = {
                    "id": variant_product.get("id"),
                    "name": variant_product.get("name"),
                    "order_items": [],
                }

            order_item_payload = dict(item)
            order_item_payload.pop("product", None)
            variants[variant_id]["order_items"].append(order_item_payload)

        response_data = []
        for product_group in grouped_products.values():
            variant_list = []
            for variant_group in product_group["variants"].values():
                variant_list.append(
                    {
                        "id": variant_group["id"],
                        "name": variant_group["name"],
                        "order_items": variant_group["order_items"],
                    }
                )

            response_data.append(
                {
                    "product": product_group["product"],
                    "variants": variant_list,
                }
            )

        return response.Response(response_data)

    @decorators.action(
        methods=["post"],
        detail=True,
        url_path="approve",
        url_name="approve",
    )
    def approve(self, request, pk=None):
        """Approve and save the invoice in quickbooks"""
        invoice: Invoice = self.get_object()
        # if invoice.status != BillStatusChoices.DRAFT:
        #     raise ValidationError("Only draft bills can be approved")
        # if invoice.total_amount <= 0:
        #     raise ValidationError(
        #         "Cannot approve bill with zero or negative total amount"
        #     )
        # if not invoice.billing_address:
        #     raise ValidationError("Bill must have billing address to be approved")

        qb_client = get_qbo_client()
        if not qb_client:
            next_url = get_next_page_url(request)
            return response.Response(
                {
                    "url": get_authorization_url(next_url=next_url),
                    "message": "QBO Authorization Needed",
                },
                status=status.HTTP_307_TEMPORARY_REDIRECT,
            )

        try:
            with transaction.atomic():
                qbo_invoice = create_qbo_invoice(
                    qb_client=qb_client, invoice_instance=invoice
                )
                attachment_stats = attach_invoice_assets_to_qbo(
                    qb_client=qb_client,
                    qbo_invoice=qbo_invoice,
                    invoice_instance=invoice,
                    attachment_scope="non_email_only",
                )
                invoice.qbo_id = qbo_invoice.Id
                if invoice.status == BillStatusChoices.DRAFT:
                    # only change the status to approved if it was draft, don't change it if it was already approved or sent or paid or deposited or cancelled
                    invoice.status = BillStatusChoices.APPROVED
                invoice.save()

        except QuickbooksException as exc:
            if handle_qbo_auth_failure(exc):
                next_url = get_next_page_url(request)
                return response.Response(
                    {
                        "url": get_authorization_url(next_url=next_url),
                        "message": "QBO session expired. Please re-authorize.",
                    },
                    status=status.HTTP_307_TEMPORARY_REDIRECT,
                )
            raise ValidationError(f"QuickBooks sync failed: {str(exc)}")
        except Exception:
            raise
        return response.Response(
            {
                "message": "Invoice approved and saved in quickbooks",
                "attachments_uploaded": attachment_stats["uploaded_count"],
                "attachments_failed": attachment_stats["failed_count"],
            },
            status=status.HTTP_200_OK,
        )

    @decorators.action(
        methods=["post"],
        detail=True,
        url_path="send-to-client",
        url_name="send_to_client",
    )
    def send_to_client(self, request, pk):
        invoice: Invoice = self.get_object()
        qb_client = get_qbo_client()

        if not qb_client:
            next_url = get_next_page_url(request)
            return response.Response(
                {"url": get_authorization_url(next_url=next_url)},
                status=status.HTTP_307_TEMPORARY_REDIRECT,
            )

        try:
            with transaction.atomic():
                qbo_invoice = get_qbo_invoice(
                    qb_client=qb_client, qbo_invoice_id=invoice.qbo_id
                )
                attachment_stats = attach_invoice_assets_to_qbo(
                    qb_client=qb_client,
                    qbo_invoice=qbo_invoice,
                    invoice_instance=invoice,
                    attachment_scope="email_only",
                )
                qbo_invoice.send(qb=qb_client)
                if invoice.status == BillStatusChoices.APPROVED:
                    # only change the status to sent if it was approved, don't change it if it was already sent or paid or deposited or cancelled
                    invoice.status = BillStatusChoices.SENT
                invoice.save()

        except QuickbooksException as exc:
            if handle_qbo_auth_failure(exc):
                next_url = get_next_page_url(request)
                return response.Response(
                    {
                        "url": get_authorization_url(next_url=next_url),
                        "message": "QBO session expired. Please re-authorize.",
                    },
                    status=status.HTTP_307_TEMPORARY_REDIRECT,
                )
            raise ValidationError(f"QuickBooks sync failed: {str(exc)}")

        return response.Response(
            {
                "message": "Invoice sent to client",
                "email_attachments_uploaded": attachment_stats["uploaded_count"],
                "email_attachments_failed": attachment_stats["failed_count"],
            },
            status=status.HTTP_200_OK,
        )

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="status",
                description="status of the receivables",
                required=True,
                type=OpenApiTypes.INT,
                location=OpenApiParameter.QUERY,
                enum=[
                    "ready_to_bill",
                    "generated",
                    "sent",
                    "paid",
                    "overdue",
                ],
            ),
            OpenApiParameter(
                name="search",
                description="Search receivables by name, code, client, or related task",
                required=False,
                type=OpenApiTypes.STR,
                location=OpenApiParameter.QUERY,
            ),
        ],
    )
    @decorators.action(methods=["get"], detail=False, url_path="receivables")
    def get_receivables(self, request, *args, **kwargs):
        invoices = (
            Invoice.objects.all()
            .select_related("client")
            .annotate(
                _name=Case(
                    When(
                        Q(name="") | Q(name__isnull=True),
                        then=F("project__name"),
                    ),
                    default=F("name"),
                    output_field=CharField(),
                ),
                type=Value("invoice"),
                related_tasks=ArrayAgg(
                    "task_lines__task__name",
                    distinct=True,
                    filter=Q(task_lines__task__isnull=False),
                ),
                amount=F("total_amount"),
                client_info=Case(
                    When(
                        client__isnull=False,
                        then=JSONObject(
                            id=F("client__id"),
                            name=F("client__name"),
                            image=F("client__image"),
                        ),
                    ),
                    default=None,
                ),
                code=Concat(
                    Value("INV-"),
                    Func(
                        Cast(F("id"), output_field=CharField()),
                        Value(5),
                        Value("0"),
                        function="LPAD",
                        output_field=CharField(),
                    ),
                ),
                status_weight=Case(
                    When(
                        status=BillStatusChoices.DRAFT,
                        then=Value(1),
                    ),
                    When(
                        status=BillStatusChoices.APPROVED,
                        then=Value(2),
                    ),
                    When(
                        status=BillStatusChoices.SENT,
                        then=Value(3),
                    ),
                    When(
                        status=BillStatusChoices.PAID,
                        then=Value(4),
                    ),
                    default=Value(5),
                ),  # to order by certain statuses first
            )
        )
        projects = Project.objects.annotate(
            _name=F("name"),
            type=Value("project"),
            related_tasks=ArrayAgg(
                "tasks__name",
                distinct=True,
                filter=Q(
                    tasks__is_billable=True, tasks__invoice_task_line__isnull=True
                ),
            ),  # the ready to bill tasks that are not yet billed
            amount=F("billing_amount"),
            client_info=Case(
                When(
                    client__isnull=False,
                    then=JSONObject(
                        id=F("client__id"),
                        name=F("client__name"),
                        image=F("client__image"),
                    ),
                ),
                default=None,
            ),
            status_weight=Case(
                When(
                    status=ProjectStatusChoices.COMPLETED,
                    then=Value(1),
                ),
                default=Value(2),
            ),
        )

        search = request.query_params.get("search", "").strip()
        if search:
            invoices = invoices.filter(
                Q(_name__icontains=search)
                | Q(code__icontains=search)
                | Q(client__name__icontains=search)
                | Q(client__email__icontains=search)
                | Q(client__code__icontains=search)
                | Q(project__name__icontains=search)
                | Q(project__code__icontains=search)
                | Q(task_lines__name__icontains=search)
                | Q(task_lines__task__name__icontains=search)
            )
            projects = projects.filter(
                Q(_name__icontains=search)
                | Q(code__icontains=search)
                | Q(client__name__icontains=search)
                | Q(client__email__icontains=search)
                | Q(client__code__icontains=search)
                | Q(tasks__name__icontains=search)
            )

        invoices = invoices.values(
            "id",
            "_name",
            "code",
            "client_info",
            "related_tasks",
            "type",
            "amount",
            "status",
        )
        projects = projects.values(
            "id",
            "_name",
            "code",
            "client_info",
            "related_tasks",
            "type",
            "amount",
            "status",
        )

        qs = QuerySet()

        status = request.query_params.get("status")
        if status == "ready_to_bill":
            qs = projects.filter(
                related_tasks__isnull=False,
            )
        elif status == "generated":
            qs = invoices.filter(
                status__in=[BillStatusChoices.DRAFT, BillStatusChoices.APPROVED]
            )
        elif status == "sent":
            qs = invoices.filter(status__in=[BillStatusChoices.SENT])
        elif status == "paid":
            qs = invoices.filter(
                status__in=[BillStatusChoices.PAID, BillStatusChoices.DEPOSITED]
            )
        elif status == "overdue":
            qs = invoices.filter(due_date__lt=timezone.now().date())

        qs = qs.distinct().order_by("status_weight", "-created_at")

        for item in qs:
            item["name"] = item.pop("_name") or ""
            if item["type"] == "invoice":
                item["status_display"] = BillStatusChoices.get_display(item["status"])
            else:
                item["status_display"] = ProjectStatusChoices.get_display(
                    item["status"]
                )

        return self.get_paginated_response(self.paginate_queryset(qs))

    @decorators.action(methods=["get", "post"], detail=True, url_path="payments")
    def cl_payments(self, request, pk):
        if request.method == "POST":
            serializer = self.get_serializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            serializer.save()
            return response.Response(serializer.data)

        page = self.paginate_queryset(InvoicePayment.objects.filter(invoice_id=pk))
        return self.get_paginated_response(self.get_serializer(page, many=True).data)

    @decorators.action(methods=["patch"], detail=True, url_path="update-status")
    def update_status(self, request, pk):
        invoice = self.get_object()
        serializer = self.get_serializer(
            invoice,
            data={"status": request.data.get("status")},
            partial=True,
        )
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            serializer.save()
        return response.Response(serializer.data, status=status.HTTP_200_OK)

    @extend_schema(
        methods=["get"],
        parameters=[
            OpenApiParameter(
                name="id",
                description="Task ID",
                required=False,
                type=OpenApiTypes.INT,
            ),
            OpenApiParameter(
                name="project",
                description="Project ID",
                required=True,
                type=OpenApiTypes.INT,
            ),
        ],
    )
    @decorators.action(
        methods=["get"],
        detail=False,
        url_path="billable-tasks",
        filterset_class=BillableTaskFilterSet,
        pagination_class=DummyPagination,
    )
    def get_billable_tasks(self, request):
        """Fetch billable tasks for a given project (is_billable=True and no existing invoice item)"""  # TODO: check for existing invoice items to avoid double billing
        queryset = (
            Task.objects.filter(
                # purchase_order__isnull=False,
                is_billable=True,
                invoice_task_line__isnull=True,
            )
            .alias(
                total_elapsed_time=Coalesce(
                    Subquery(
                        TimeTracker.objects.filter(
                            task_id=OuterRef("pk"), task__is_timer_billable=True
                        )
                        .values("task_id")
                        .annotate(total=Sum("total_duration", default=timedelta(0)))
                        .values("total")[:1]
                    ),
                    timedelta(0),
                ),
                total_subtask_elapsed_time=Coalesce(
                    Subquery(
                        TimeTracker.objects.filter(
                            task__parent_id=OuterRef("pk"),
                            task__parent__is_timer_billable=True,
                        )
                        .values("task__parent_id")
                        .annotate(total=Sum("total_duration", default=timedelta(0)))
                        .values("total")[:1]
                    ),
                    timedelta(0),
                ),
                total_revision_elapsed_time=Coalesce(
                    Subquery(
                        TimeTracker.objects.filter(
                            task__parent_version_id=OuterRef("pk"),
                            task__parent_version__is_timer_billable=True,
                        )
                        .values("task__parent_version_id")
                        .annotate(total=Sum("total_duration", default=timedelta(0)))
                        .values("total")[:1]
                    ),
                    timedelta(0),
                ),
                total_duration=F("total_elapsed_time")
                + F("total_subtask_elapsed_time")
                + F("total_revision_elapsed_time"),
                total_elapsed_hour=Round(
                    ExpressionWrapper(
                        Extract("total_duration", "epoch") / 3600.0,
                        output_field=FloatField(),
                    ),
                    2,
                ),
                total_subtask_elapsed_hour=Round(
                    ExpressionWrapper(
                        Extract("total_subtask_elapsed_time", "epoch") / 3600.0,
                        output_field=FloatField(),
                    ),
                    2,
                ),
                co_items_total=Subquery(
                    POItem.objects.filter(
                        client_order_item__order_id=OuterRef("customer_order_id"),
                        order__vendor__vendor_type=VendorTypeChoices.PRODUCT,
                    )
                    .order_by()
                    .values("client_order_item__order_id")
                    .annotate(total=Sum("amount", default=Decimal(0)))
                    .values("total")[:1]
                ),
                co_services_total=Subquery(
                    OrderVendorService.objects.filter(
                        customer_order_id=OuterRef("customer_order_id"),
                    )
                    .values("customer_order_id")
                    .annotate(total=Sum("amount", default=Decimal(0)))
                    .values("total")[:1]
                ),
                # CO-linked PO shipping/tax (not task.purchase_order tag)
                co_po_shipping_total=Subquery(
                    POOrder.objects.filter(
                        vendor__vendor_type=VendorTypeChoices.PRODUCT,
                        items__client_order_item__order_id=OuterRef(
                            "customer_order_id"
                        ),
                    )
                    .order_by()
                    .values("items__client_order_item__order_id")
                    .annotate(
                        total=Coalesce(Sum("shipping_cost", distinct=True), Decimal(0))
                    )
                    .values("total")[:1]
                ),
                co_po_tax_total=Subquery(
                    POOrder.objects.filter(
                        vendor__vendor_type=VendorTypeChoices.PRODUCT,
                        items__client_order_item__order_id=OuterRef(
                            "customer_order_id"
                        ),
                    )
                    .order_by()
                    .values("items__client_order_item__order_id")
                    .annotate(
                        total=Coalesce(Sum("tax_amount", distinct=True), Decimal(0))
                    )
                    .values("total")[:1]
                ),
            )
            .annotate(
                amt_total_product=Coalesce(F("co_items_total"), Decimal(0)),
                amt_total_service=Coalesce(F("co_services_total"), Decimal(0)),
                amt_total_time=ExpressionWrapper(
                    F("total_elapsed_hour") * F("project__hourly_rate"),
                    output_field=DecimalField(max_digits=16, decimal_places=3),
                ),
                amt_total_shipping=Coalesce(F("shipment__amount"), Decimal(0))
                + Coalesce(F("co_po_shipping_total"), Decimal(0)),
                amt_total_tax=Coalesce(F("shipment__tax_amount"), Decimal(0))
                + Coalesce(F("co_po_tax_total"), Decimal(0)),
                subtotal=Round(
                    F("amt_total_product")
                    + F("amt_total_service")
                    + F("amt_total_time")
                    + F("amt_total_shipping")
                    + F("amt_total_tax"),
                    2,
                ),
                time_tracking=JSONObject(
                    hourly_rate=F("project__hourly_rate"),
                    elapsed_hours=F("total_elapsed_hour"),
                    elapsed_subtasks_hours=F("total_subtask_elapsed_hour"),
                ),
                _purchase_order=Case(
                    When(
                        purchase_order__isnull=False,
                        then=JSONObject(id=F("purchase_order_id")),
                    ),
                    default=Value(None),
                ),
                _customer_order=Case(
                    When(
                        customer_order__isnull=False,
                        then=JSONObject(id=F("customer_order_id")),
                    ),
                    default=Value(None),
                ),
                shipping=Case(
                    When(
                        shipment__isnull=False,
                        then=JSONObject(
                            id=F("shipment_id"),
                            ship_via=F("shipment__ship_via"),
                            tracking_number=F("shipment__tracking_number"),
                            subtotal=F("shipment__subtotal"),
                            tax_amount=F("shipment__tax_amount"),
                            amount=F("shipment__amount"),
                        ),
                    ),
                    default=Value(None),
                ),
            )
            .values(
                "id",
                "name",
                "amt_total_product",
                "amt_total_service",
                "amt_total_time",
                "amt_total_shipping",
                "amt_total_tax",
                "subtotal",
                "time_tracking",
                "project",
                "shipping",
                "_purchase_order",
                "_customer_order",
            )
        )
        page = self.paginate_queryset(self.filter_queryset(queryset))

        for item in page:
            item["purchase_order"] = item.pop("_purchase_order", None)
            item["customer_order"] = item.pop("_customer_order", None)

        return self.get_paginated_response(page)

    @decorators.action(
        methods=["get"], detail=False, url_path="co-audit/(?P<customer_order>[^/.]+)"
    )
    def get_co_audit(self, request, customer_order, *args, **kwargs):
        co_id = customer_order
        items = OrderItem.objects.prefetch_related(
            Prefetch(
                "purchase_order_items",
                queryset=POItem.objects.filter(
                    order__vendor__vendor_type=VendorTypeChoices.PRODUCT,
                ),
            ),
        ).filter(order_id=co_id)

        services = OrderVendorService.objects.filter(
            customer_order_id=co_id
        ).exclude(
            client_order_item__isnull=False
        )  # only the services that don't belong to any COItem. Those services are calculated for that COItem

        items_serializer = AuditCOItemSerializer(items, many=True)
        services_serializer = POItemServiceLinkSerializer(services, many=True)

        return response.Response(
            {"items": items_serializer.data, "services": services_serializer.data}
        )

    @decorators.action(methods=["get"], detail=True, url_path="client-billing-summary")
    def client_billing_summary(self, request, pk, *args, **kargs):
        summary = Invoice.objects.filter(project_id=pk).aggregate(
            invoice_total=Coalesce(
                Sum("total_amount"),
                Decimal("0.00"),
                output_field=DecimalField(max_digits=16, decimal_places=3),
            ),
            paid_total=Coalesce(
                Sum(
                    "total_amount",
                    filter=Q(status=BillStatusChoices.PAID),
                ),
                Decimal("0.00"),
                output_field=DecimalField(max_digits=16, decimal_places=3),
            ),
        )
        total_amount = summary["invoice_total"]
        paid = summary["paid_total"]
        return response.Response(
            {
                "total_amount": total_amount,
                "paid": paid,
                "due": total_amount - paid,
            }
        )

    @decorators.action(methods=["get"], detail=False, url_path="client-invoice-analytics")
    def client_invoice_analytics(self, request, *args, **kwargs):
        user = request.user

        # if user.role not in [
        #     UserRoleChoices.COMPANY_ADMIN,
        #     UserRoleChoices.COMPANY_MANAGER,
        # ]:
        #     raise PermissionDenied("Only company admins can access this endpoint")

        period = request.query_params.get("period", "year")
        client_id = request.query_params.get("client")
        company_id = request.query_params.get("company") or user.company_id

        invoice_filters = {
            "client__company_id": company_id,
            # "status": BillStatusChoices.PAID,
        }

        # Optional client filter
        if client_id:
            invoice_filters["client_id"] = client_id

        today = timezone.localdate()

        if period == "year":
            date_from = date(today.year - 1, today.month, 1)

            date_to = date(
                today.year + (today.month == 12),
                (today.month % 12) + 1,
                1,
            )

            invoice_data = (
                Invoice.objects
                .filter(
                    **invoice_filters,
                    bill_date__gte=date_from,
                    bill_date__lt=date_to,
                )
                .annotate(month=TruncMonth("bill_date"))
                .values("month")
                .annotate(total_amount=Sum("total_amount"))
                .order_by("month")
            )

        elif period == "month":
            date_from = date(today.year, today.month, 1)

            date_to = date(
                today.year + (today.month == 12),
                (today.month % 12) + 1,
                1,
            )

            invoice_data = (
                Invoice.objects
                .filter(
                    **invoice_filters,
                    bill_date__gte=date_from,
                    bill_date__lt=date_to,
                )
                .annotate(day=TruncDay("bill_date"))
                .values("day")
                .annotate(total_amount=Sum("total_amount"))
                .order_by("day")
            )

        elif period == "last_30_days":
            date_from = today - timedelta(days=30)
            date_to = today + timedelta(days=1)

            invoice_data = (
                Invoice.objects
                .filter(
                    **invoice_filters,
                    bill_date__gte=date_from,
                    bill_date__lt=date_to,
                )
                .annotate(day=TruncDay("bill_date"))
                .values("day")
                .annotate(total_amount=Sum("total_amount"))
                .order_by("day")
            )

        elif period == "quarter":
            # Current quarter
            quarter_start_month = ((today.month - 1) // 3) * 3 + 1

            date_from = date(
                today.year,
                quarter_start_month,
                1,
            )

            if quarter_start_month == 10:
                date_to = date(today.year + 1, 1, 1)
            else:
                date_to = date(
                    today.year,
                    quarter_start_month + 3,
                    1,
                )

            invoice_data = (
                Invoice.objects
                .filter(
                    **invoice_filters,
                    bill_date__gte=date_from,
                    bill_date__lt=date_to,
                )
                .annotate(quarter=TruncQuarter("bill_date"))
                .values("quarter")
                .annotate(total_amount=Sum("total_amount"))
                .order_by("quarter")
            )

        else:
            return response.Response(
                {"detail": "Invalid period."},
                status=400,
            )

        # Calculate total using the SAME filters
        total_invoice_time_period = (
            Invoice.objects
            .filter(
                **invoice_filters,
                bill_date__gte=date_from,
                bill_date__lt=date_to,
            )
            .aggregate(total=Sum("total_amount"))["total"]
            or 0
        )

        return response.Response(
            {
                "period": period,
                "client": client_id,
                "data": invoice_data,
                "total": total_invoice_time_period,
            }
    )


class InvoiceAssetViewSet(BaseModelViewSet):
    queryset = InvoiceAsset.objects.all()
    serializer_class = InvoiceAssetSerializer
    filterset_class = InvoiceAssetFilterSet


class QuickBooksIntegrationView(viewsets.GenericViewSet):
    authentication_classes = []
    permission_classes = []
    parser_classes = [CloudEventsJSONParser, JSONParser]

    @decorators.action(methods=["post", "get"], detail=False, url_path="authorize-code")
    def authorize_code(self, request, *args, **kwargs):
        code = request.data.get("code") or request.query_params.get("code")
        if not code:
            raise ValidationError("Authorization code is required")

        try:
            authorize_user(code=code)
            qb_client = get_qbo_client()
            if not qb_client:
                next_url = get_next_page_url(request)
                return response.Response(
                    {
                        "message": "QBO authorization incomplete",
                        "url": get_authorization_url(next_url=next_url),
                    },
                    status=status.HTTP_307_TEMPORARY_REDIRECT,
                )
        except Exception as exc:
            raise ValidationError(f"QBO authorization failed: {str(exc)}")
        redirect_url = get_next_page_url(request)
        if redirect_url:
            return redirect(redirect_url)
        return response.Response(
            {"message": "QBO authorization successful"},
            status=status.HTTP_200_OK,
        )

    @decorators.action(methods=["post", "get"], detail=False, url_path="listen-webhook")
    def listen_qbo_webhook(self, request):
        logging.debug(f"QBO webhook received: {request.data}")
        qbLogInstance = QBOWebhookLog()
        qbLogInstance.data = request.data
        # Enable cloud event payload format on the webhooks
        qb_client = get_qbo_client()
        try:
            execute_qbo_webhook_signal(qb_client=qb_client, data=request.data)
            qbLogInstance.passed_at = timezone.now()

        except Exception as e:
            print(e)
            qbLogInstance.failed_at = timezone.now()
            qbLogInstance.error_msg = str(e)

        finally:
            qbLogInstance.save()
        return response.Response()


class InvoiceReportView(viewsets.GenericViewSet, ExportMixin):
    @staticmethod
    def _bill_code_expression(field_name="id"):
        return Concat(
            Value("INV-"),
            Func(
                Cast(F(field_name), output_field=CharField()),
                Value(5),
                Value("0"),
                function="LPAD",
                output_field=CharField(),
            ),
        )

    @staticmethod
    def _format_invoice_report_export_value(col, value):
        if col == "is_mailed" and value is not None:
            return "Yes" if value else "No"
        return value

    @staticmethod
    def _serialize_bill_data(value):
        return json.dumps(value, default=str)

    def _apply_invoice_report_filters(self, request, qs, bill_prefix="bills__"):
        client = request.query_params.get("client")
        status_param = request.query_params.get("status")
        bill_date_from = request.query_params.get("bill_date_from")
        bill_date_to = request.query_params.get("bill_date_to")
        due_date_from = request.query_params.get("due_date_from")
        due_date_to = request.query_params.get("due_date_to")
        search = request.query_params.get("search", "").strip()
        invoice_year = request.query_params.get(
            "invoice_year"
        ) or request.query_params.get("year")
        invoice_month = request.query_params.get(
            "invoice_month"
        ) or request.query_params.get("month")
        invoice_week = request.query_params.get(
            "invoice_week"
        ) or request.query_params.get("week")
        created_at_field = f"{bill_prefix}created_at"

        if client:
            qs = qs.filter(id=client) if bill_prefix else qs.filter(client_id=client)
        if status_param:
            qs = qs.filter(**{f"{bill_prefix}status": status_param})
        if bill_date_from:
            qs = qs.filter(**{f"{bill_prefix}bill_date__gte": bill_date_from})
        if bill_date_to:
            qs = qs.filter(**{f"{bill_prefix}bill_date__lte": bill_date_to})
        if due_date_from:
            qs = qs.filter(**{f"{bill_prefix}due_date__gte": due_date_from})
        if due_date_to:
            qs = qs.filter(**{f"{bill_prefix}due_date__lte": due_date_to})
        if invoice_year:
            qs = qs.filter(**{f"{created_at_field}__year": invoice_year})
        if invoice_month:
            qs = qs.filter(**{f"{created_at_field}__month": invoice_month})
        if invoice_week:
            qs = qs.filter(
                self._invoice_report_month_week_filter(
                    created_at_field,
                    invoice_week,
                )
            )
        if search:
            search_query = (
                Q(name__icontains=search)
                | Q(**{f"{bill_prefix}name__icontains": search})
                | Q(**{f"{bill_prefix}id__icontains": search})
                | Q(**{f"{bill_prefix}project__name__icontains": search})
                | Q(**{f"{bill_prefix}order__code__icontains": search})
            )
            if not bill_prefix:
                search_query |= Q(client__name__icontains=search)
            qs = qs.filter(search_query)
        return qs

    def get_invoice_report_queryset(self, request):
        qs = User.objects.filter(role=UserRoleChoices.CLIENT)
        qs = self._apply_invoice_report_filters(request, qs, bill_prefix="bills__")
        qs = qs.filter(bills__isnull=False)
        qs = (
            qs.values("id", "name")
            .annotate(
                bills_count=Count(
                    "bills", filter=Q(bills__isnull=False), distinct=True
                ),
                subtotal=Sum("bills__subtotal", filter=Q(bills__isnull=False)),
                tax_total=Sum("bills__tax_total", filter=Q(bills__isnull=False)),
                discount_total=Sum(
                    "bills__discount_total", filter=Q(bills__isnull=False)
                ),
                total_amount=Sum("bills__total_amount", filter=Q(bills__isnull=False)),
                bills_data=JSONBAgg(
                    JSONObject(
                        id=F("bills__id"),
                        code=self._bill_code_expression("bills__id"),
                        name=F("bills__name"),
                        status=F("bills__status"),
                        subtotal=F("bills__subtotal"),
                        tax_type=F("bills__tax_type"),
                        tax_value=F("bills__tax_value"),
                        taxable_amount=F("bills__taxable_amount"),
                        tax_total=F("bills__tax_total"),
                        discount_type=F("bills__discount_type"),
                        discount_value=F("bills__discount_value"),
                        discount_total=F("bills__discount_total"),
                        amount=F("bills__total_amount"),
                        bill_date=F("bills__bill_date"),
                        due_date=F("bills__due_date"),
                        notes=F("bills__notes"),
                        is_mailed=F("bills__is_mailed"),
                        mailed_at=F("bills__mailed_at"),
                        draft_at=F("bills__draft_at"),
                        approved_at=F("bills__approved_at"),
                        sent_at=F("bills__sent_at"),
                        paid_at=F("bills__paid_at"),
                        deposited_at=F("bills__deposited_at"),
                        cancelled_at=F("bills__cancelled_at"),
                        source=F("bills__source"),
                        qbo_id=F("bills__qbo_id"),
                        project_id=F("bills__project_id"),
                        project_code=F("bills__project__code"),
                        project_name=F("bills__project__name"),
                        order_id=F("bills__order_id"),
                        order_code=F("bills__order__code"),
                        invoice_month=F("bills__created_at__month"),
                        invoice_week=self._invoice_report_month_week_case(
                            "bills__created_at"
                        ),
                        invoice_year=F("bills__created_at__year"),
                        created_at=F("bills__created_at"),
                        updated_at=F("bills__updated_at"),
                    ),
                    filter=Q(bills__isnull=False),
                ),
            )
            .order_by("name", "id")
        )
        return qs

    def get_invoice_report_export_queryset(self, request):
        qs = Invoice.objects.select_related("client", "project", "order").all()
        qs = self._apply_invoice_report_filters(request, qs, bill_prefix="")
        return qs.annotate(
            client_name=F("client__name"),
            bill_id=F("id"),
            bill_code=self._bill_code_expression("id"),
            bill_name=F("name"),
            project_code=F("project__code"),
            project_name=F("project__name"),
            order_code=F("order__code"),
            invoice_month=F("created_at__month"),
            invoice_week=self._invoice_report_month_week_case("created_at"),
            invoice_year=F("created_at__year"),
        ).order_by("client_name", "bill_date", "id")

    def _get_invoice_report_xlsx_user_filter_condition(self, request):
        client = request.query_params.get("client")
        status_param = request.query_params.get("status")
        bill_date_from = request.query_params.get("bill_date_from")
        bill_date_to = request.query_params.get("bill_date_to")
        due_date_from = request.query_params.get("due_date_from")
        due_date_to = request.query_params.get("due_date_to")
        search = request.query_params.get("search", "").strip()
        invoice_year = request.query_params.get(
            "invoice_year"
        ) or request.query_params.get("year")
        invoice_month = request.query_params.get(
            "invoice_month"
        ) or request.query_params.get("month")
        invoice_week = request.query_params.get(
            "invoice_week"
        ) or request.query_params.get("week")

        user_filters = Q()
        bill_condition = Q(bills__isnull=False)

        if client:
            user_filters &= Q(id=client)
        if status_param:
            bill_condition &= Q(bills__status=status_param)
        if bill_date_from:
            bill_condition &= Q(bills__bill_date__gte=bill_date_from)
        if bill_date_to:
            bill_condition &= Q(bills__bill_date__lte=bill_date_to)
        if due_date_from:
            bill_condition &= Q(bills__due_date__gte=due_date_from)
        if due_date_to:
            bill_condition &= Q(bills__due_date__lte=due_date_to)
        if invoice_year:
            bill_condition &= Q(bills__created_at__year=invoice_year)
        if invoice_month:
            bill_condition &= Q(bills__created_at__month=invoice_month)
        if invoice_week:
            bill_condition &= self._invoice_report_month_week_filter(
                "bills__created_at",
                invoice_week,
            )
        return user_filters, bill_condition

    def _apply_invoice_report_xlsx_user_filters(self, request, qs):
        user_filters, bill_condition = (
            self._get_invoice_report_xlsx_user_filter_condition(request)
        )
        qs = qs.filter(user_filters).annotate(
            report_bills=FilteredRelation(
                "bills",
                condition=bill_condition,
            )
        )
        search = request.query_params.get("search", "").strip()
        if search:
            qs = qs.filter(
                Q(name__icontains=search)
                | Q(report_bills__name__icontains=search)
                | Q(report_bills__id__icontains=search)
                | Q(report_bills__project__name__icontains=search)
                | Q(report_bills__order__code__icontains=search)
            )
        return qs

    def get_invoice_report_xlsx_queryset(self, request):
        qs = User.objects.filter(role=UserRoleChoices.CLIENT)
        qs = self._apply_invoice_report_xlsx_user_filters(request, qs)

        return (
            qs.annotate(
                invoice_year=F("report_bills__created_at__year"),
                invoice_month=F("report_bills__created_at__month"),
                invoice_week=self._invoice_report_month_week_case(
                    "report_bills__created_at"
                ),
            )
            .values(
                "id",
                "name",
                "invoice_year",
                "invoice_month",
                "invoice_week",
            )
            .annotate(
                invoice_count=Count("report_bills", distinct=True),
                invoice_total_bill=Coalesce(
                    Sum("report_bills__total_amount"),
                    Value(Decimal("0.00")),
                    output_field=DecimalField(max_digits=18, decimal_places=3),
                ),
            )
            .filter(invoice_count__gt=0)
            .order_by("name", "invoice_year", "invoice_month", "invoice_week")
        )

    def get_invoice_report_xlsx_item_queryset(self, request):
        direct_order_items = (
            self.get_invoice_report_export_queryset(request)
            .filter(order__items__isnull=False)
            .annotate(
                order_item_id=F("order__items__id"),
                parent_product_name=F("order__items__product__parent__name"),
                product_name=F("order__items__product__name"),
                item_quantity=F("order__items__quantity"),
                unit_price=Case(
                    When(
                        order__items__unit_price__gt=0,
                        then=F("order__items__unit_price"),
                    ),
                    When(
                        order__items__product__unit_price__gt=0,
                        then=F("order__items__product__unit_price"),
                    ),
                    When(
                        order__items__product__parent__unit_price__gt=0,
                        then=F("order__items__product__parent__unit_price"),
                    ),
                    default=Coalesce(
                        "order__items__unit_price",
                        "order__items__product__unit_price",
                        "order__items__product__parent__unit_price",
                    ),
                    output_field=DecimalField(max_digits=16, decimal_places=3),
                ),
            )
            .values(
                "client_id",
                "client_name",
                "bill_id",
                "bill_code",
                "bill_name",
                "order_id",
                "order_code",
                "invoice_year",
                "invoice_month",
                "invoice_week",
                "order_item_id",
                "parent_product_name",
                "product_name",
                "item_quantity",
                "unit_price",
            )
            .order_by("client_name", "bill_date", "bill_id", "order_item_id")
        )
        co_line_items = (
            self.get_invoice_report_export_queryset(request)
            .filter(customer_order_lines__items__isnull=False)
            .annotate(
                order_item_id=F("customer_order_lines__items__id"),
                parent_product_name=F(
                    "customer_order_lines__items__product__parent__name"
                ),
                product_name=F("customer_order_lines__items__product__name"),
                item_quantity=F("customer_order_lines__items__quantity"),
                unit_price=Case(
                    When(
                        customer_order_lines__unit_price__gt=0,
                        then=F("customer_order_lines__unit_price"),
                    ),
                    When(
                        customer_order_lines__items__unit_price__gt=0,
                        then=F("customer_order_lines__items__unit_price"),
                    ),
                    When(
                        customer_order_lines__items__product__unit_price__gt=0,
                        then=F("customer_order_lines__items__product__unit_price"),
                    ),
                    When(
                        customer_order_lines__items__product__parent__unit_price__gt=0,
                        then=F(
                            "customer_order_lines__items__product__parent__unit_price"
                        ),
                    ),
                    default=Coalesce(
                        "customer_order_lines__items__unit_price",
                        "customer_order_lines__items__product__unit_price",
                        "customer_order_lines__items__product__parent__unit_price",
                        "customer_order_lines__unit_price",
                    ),
                    output_field=DecimalField(max_digits=16, decimal_places=3),
                ),
                co_order_id=F("customer_order_lines__customer_order_id"),
                co_order_code=F("customer_order_lines__customer_order__code"),
            )
            .values(
                "client_id",
                "client_name",
                "bill_id",
                "bill_code",
                "bill_name",
                "co_order_id",
                "co_order_code",
                "invoice_year",
                "invoice_month",
                "invoice_week",
                "order_item_id",
                "parent_product_name",
                "product_name",
                "item_quantity",
                "unit_price",
            )
            .order_by("client_name", "bill_date", "bill_id", "order_item_id")
        )

        rows_by_key = {}
        for row in direct_order_items:
            rows_by_key[(row.get("bill_id"), row.get("order_item_id"))] = row

        for row in co_line_items:
            row["order_id"] = row.pop("co_order_id")
            row["order_code"] = row.pop("co_order_code")
            rows_by_key.setdefault(
                (row.get("bill_id"), row.get("order_item_id")),
                row,
            )

        return sorted(
            rows_by_key.values(),
            key=lambda row: (
                (row.get("client_name") or "").lower(),
                row.get("bill_id") or 0,
                row.get("order_item_id") or 0,
            ),
        )

    @staticmethod
    def _invoice_report_decimal(value):
        if value is None:
            return Decimal("0.00")
        if isinstance(value, Decimal):
            return value
        return Decimal(str(value))

    @classmethod
    def _invoice_report_usd(cls, value):
        value = cls._invoice_report_decimal(value)
        if not value:
            return ""
        return f"$ {format_money(value)}"

    @classmethod
    def _invoice_report_unit_price(cls, value):
        if value is None:
            return ""
        value = cls._invoice_report_decimal(value)
        return f"$ {format_money(value)}"

    @staticmethod
    def _invoice_report_client_id(row):
        return (
            row.get("client_id") if row.get("client_id") is not None else row.get("id")
        )

    @classmethod
    def _invoice_report_client_name(cls, row):
        client_id = cls._invoice_report_client_id(row)
        return row.get("client_name") or row.get("name") or f"Client {client_id}"

    @staticmethod
    def _invoice_report_month_label(year, month):
        try:
            month_label = month_abbr[int(month)]
        except (TypeError, ValueError, IndexError):
            month_label = str(month or "")
        return f"{month_label} {year or ''}".strip()

    @classmethod
    def _invoice_report_period_label(cls, year, month, week):
        month_label = cls._invoice_report_month_label(year, month)
        week_label = f"Week {week}" if week else "No Week"
        return f"{month_label} {week_label}".strip()

    @classmethod
    def _invoice_report_week_sheet_title(cls, year, month, week):
        month_label = cls._invoice_report_month_label(year, month)
        week_label = f"W{week}" if week else "No Week"
        return f"{month_label} {week_label}".strip()

    @staticmethod
    def _invoice_report_month_week_case(field_name):
        return Case(
            When(**{f"{field_name}__day__lte": 7}, then=Value(1)),
            When(**{f"{field_name}__day__lte": 14}, then=Value(2)),
            When(**{f"{field_name}__day__lte": 21}, then=Value(3)),
            default=Value(4),
            output_field=IntegerField(),
        )

    @staticmethod
    def _invoice_report_month_week_filter(field_name, week):
        try:
            week = int(week)
        except (TypeError, ValueError):
            return Q()
        if week == 1:
            return Q(**{f"{field_name}__day__lte": 7})
        if week == 2:
            return Q(
                **{
                    f"{field_name}__day__gte": 8,
                    f"{field_name}__day__lte": 14,
                }
            )
        if week == 3:
            return Q(
                **{
                    f"{field_name}__day__gte": 15,
                    f"{field_name}__day__lte": 21,
                }
            )
        if week == 4:
            return Q(**{f"{field_name}__day__gte": 22})
        return Q()

    @staticmethod
    def _invoice_report_sort_key(value):
        if isinstance(value, tuple):
            return tuple(
                InvoiceReportView._invoice_report_sort_key(item) for item in value
            )
        try:
            return int(value or 0)
        except (TypeError, ValueError):
            return 0

    @staticmethod
    def _safe_invoice_report_sheet_title(title):
        cleaned = "".join("_" if char in "[]:*?/\\" else char for char in title)
        return (cleaned or "Sheet")[:31]

    @staticmethod
    def _unique_invoice_report_headers(headers):
        seen = defaultdict(int)
        used_headers = set()
        unique_headers = []
        for header in headers:
            seen[header] += 1
            unique_header = header
            while unique_header in used_headers:
                seen[header] += 1
                unique_header = f"{header} ({seen[header]})"
            used_headers.add(unique_header)
            unique_headers.append(unique_header)
        return unique_headers

    @classmethod
    def _invoice_report_amount_row(
        cls,
        label,
        clients,
        values_by_client,
    ):
        values = [label]
        row_total = Decimal("0.00")
        for client_id, _client_name in clients:
            value = cls._invoice_report_decimal(values_by_client.get(client_id))
            row_total += value
            values.append(cls._invoice_report_usd(value))
        values.append(cls._invoice_report_usd(row_total))
        return values

    @classmethod
    def _get_invoice_report_pivot_sheet_data(
        cls,
        clients,
        periods,
        amount_map,
        include_grand_total=True,
        include_month_totals=True,
    ):
        headers = [
            "Invoice Period",
            *[client_name for _id, client_name in clients],
            "TOTAL",
        ]
        data_rows = []

        periods_by_month = defaultdict(list)
        for period in periods:
            periods_by_month[(period[0], period[1])].append(period)

        for month_key in sorted(periods_by_month, key=cls._invoice_report_sort_key):
            month_periods = sorted(
                periods_by_month[month_key], key=cls._invoice_report_sort_key
            )
            for period in month_periods:
                values_by_client = {
                    client_id: amount_map.get((period, client_id), Decimal("0.00"))
                    for client_id, _client_name in clients
                }
                data_rows.append(
                    cls._invoice_report_amount_row(
                        cls._invoice_report_period_label(*period),
                        clients,
                        values_by_client,
                    )
                )

            if include_month_totals:
                subtotal_by_client = {
                    client_id: sum(
                        (
                            amount_map.get((period, client_id), Decimal("0.00"))
                            for period in month_periods
                        ),
                        Decimal("0.00"),
                    )
                    for client_id, _client_name in clients
                }
                data_rows.append(
                    cls._invoice_report_amount_row(
                        f"{cls._invoice_report_month_label(*month_key)} Total",
                        clients,
                        subtotal_by_client,
                    )
                )

        if include_grand_total:
            grand_by_client = {
                client_id: sum(
                    (
                        amount_map.get((period, client_id), Decimal("0.00"))
                        for period in periods
                    ),
                    Decimal("0.00"),
                )
                for client_id, _client_name in clients
            }
            data_rows.append(
                cls._invoice_report_amount_row(
                    "Grand Total",
                    clients,
                    grand_by_client,
                )
            )

        return headers, data_rows

    @classmethod
    def _get_invoice_report_grouped_data_sheet_data(cls, rows):
        headers = [
            "Client ID",
            "Client Name",
            "Invoice Year",
            "Invoice Month",
            "Invoice Week",
            "Invoice Count",
            "Invoice Total Bill",
        ]
        data_rows = []
        for row in rows:
            data_rows.append(
                [
                    cls._invoice_report_client_id(row),
                    cls._invoice_report_client_name(row),
                    row.get("invoice_year"),
                    row.get("invoice_month"),
                    row.get("invoice_week"),
                    row.get("invoice_count"),
                    cls._invoice_report_usd(row.get("invoice_total_bill")),
                ]
            )
        return headers, data_rows

    @classmethod
    def _invoice_report_product_label(cls, row):
        product_name = row.get("product_name") or "Item"
        parent_product_name = row.get("parent_product_name")
        if parent_product_name and parent_product_name != product_name:
            product_name = f"{parent_product_name} - {product_name}"

        details = []

        if details:
            product_name = f"{product_name} "
        return product_name

    @classmethod
    def _get_invoice_report_item_sheet_data(cls, item_rows):
        headers = [
            "Client ID",
            "Client Name",
            "Bill ID",
            "Bill Code",
            "Bill Name",
            "Order ID",
            "Order Code",
            "Invoice Year",
            "Invoice Month",
            "Invoice Week",
            "Order Item ID",
            "Product",
            "Pieces",
            "Unit Price",
        ]
        data_rows = []
        for row in item_rows:
            data_rows.append(
                [
                    cls._invoice_report_client_id(row),
                    cls._invoice_report_client_name(row),
                    row.get("bill_id"),
                    row.get("bill_code"),
                    row.get("bill_name"),
                    row.get("order_id"),
                    row.get("order_code"),
                    row.get("invoice_year"),
                    row.get("invoice_month"),
                    row.get("invoice_week"),
                    row.get("order_item_id"),
                    cls._invoice_report_product_label(row),
                    row.get("item_quantity") or "",
                    cls._invoice_report_unit_price(row.get("unit_price")),
                ]
            )
        return headers, data_rows

    @classmethod
    def _append_invoice_report_item_blocks(
        cls,
        rows,
        headers,
        clients,
        item_rows,
        periods=None,
    ):
        if not item_rows:
            return rows

        period_set = set(periods or [])
        filtered_item_rows = []
        for row in item_rows:
            period = (
                row.get("invoice_year"),
                row.get("invoice_month"),
                row.get("invoice_week"),
            )
            if period_set and period not in period_set:
                continue
            filtered_item_rows.append(row)

        if not filtered_item_rows:
            return rows

        row_width = max(len(headers), 3)

        def table_row(first="", second="", third=""):
            return [first, second, third, *[""] * (row_width - 3)]

        rows = [
            *rows,
            table_row(),
            table_row(),
            table_row(),
            table_row("ORDER ITEMS", ""),
        ]

        for client_id, client_name in clients:
            client_item_rows = [
                row
                for row in filtered_item_rows
                if cls._invoice_report_client_id(row) == client_id
            ]
            if not client_item_rows:
                continue

            rows.append(table_row())
            rows.append(table_row(f"Client: {client_name}", "Pieces", "Unit Price"))

            grouped_invoices = defaultdict(list)
            for row in client_item_rows:
                grouped_invoices[
                    (
                        row.get("bill_id"),
                        row.get("bill_code"),
                        row.get("bill_name"),
                        row.get("order_code"),
                    )
                ].append(row)

            for invoice_key in sorted(
                grouped_invoices,
                key=lambda key: cls._invoice_report_sort_key(key[0]),
            ):
                _bill_id, bill_code, bill_name, order_code = invoice_key
                invoice_label = bill_code or bill_name or "Invoice"
                if order_code:
                    invoice_label = f"{invoice_label} / {order_code}"
                rows.append(table_row(invoice_label, ""))
                for item_row in grouped_invoices[invoice_key]:
                    rows.append(
                        table_row(
                            cls._invoice_report_product_label(item_row),
                            item_row.get("item_quantity") or "",
                            cls._invoice_report_unit_price(item_row.get("unit_price")),
                        )
                    )

        return rows

    @classmethod
    def _write_invoice_report_styleframe_sheet(cls, writer, sheet_name, headers, rows):
        headers = cls._unique_invoice_report_headers(headers)
        records = [
            {header: value for header, value in zip(headers, row)} for row in rows
        ] or [dict.fromkeys(headers, "")]
        sf = StyleFrame(records)
        sf.to_excel(
            writer,
            sheet_name=sheet_name,
            best_fit=headers,
            index=False,
        )
        worksheet = writer.book[sheet_name]
        for row in worksheet.iter_rows():
            for cell in row:
                if cell.value == "ORDER ITEMS":
                    cell.font = Font(bold=True)

    @classmethod
    def _build_invoice_report_xlsx(cls, rows, item_rows=None):
        item_rows = item_rows or []
        clients = sorted(
            {
                (
                    cls._invoice_report_client_id(row),
                    cls._invoice_report_client_name(row),
                )
                for row in rows
            },
            key=lambda item: (item[1].lower(), item[0]),
        )
        periods = sorted(
            {
                (
                    row.get("invoice_year"),
                    row.get("invoice_month"),
                    row.get("invoice_week"),
                )
                for row in rows
            },
            key=cls._invoice_report_sort_key,
        )

        amount_map = defaultdict(Decimal)
        for row in rows:
            period = (
                row.get("invoice_year"),
                row.get("invoice_month"),
                row.get("invoice_week"),
            )
            amount_map[(period, cls._invoice_report_client_id(row))] += (
                cls._invoice_report_decimal(row.get("invoice_total_bill"))
            )

        bytes_io = io.BytesIO()
        with StyleFrame.ExcelWriter(bytes_io) as writer:
            headers, data_rows = cls._get_invoice_report_pivot_sheet_data(
                clients,
                periods,
                amount_map,
            )
            cls._write_invoice_report_styleframe_sheet(
                writer,
                "SUMMARY",
                headers,
                data_rows,
            )

            headers, data_rows = cls._get_invoice_report_grouped_data_sheet_data(rows)
            cls._write_invoice_report_styleframe_sheet(
                writer,
                "Grouped Data",
                headers,
                cls._append_invoice_report_item_blocks(
                    data_rows,
                    headers,
                    clients,
                    item_rows,
                ),
            )

            if item_rows:
                headers, data_rows = cls._get_invoice_report_item_sheet_data(item_rows)
                cls._write_invoice_report_styleframe_sheet(
                    writer,
                    "Order Items",
                    headers,
                    data_rows,
                )

            months = sorted(
                {(period[0], period[1]) for period in periods},
                key=cls._invoice_report_sort_key,
            )
            for month_key in months:
                month_periods = [
                    period for period in periods if (period[0], period[1]) == month_key
                ]
                headers, data_rows = cls._get_invoice_report_pivot_sheet_data(
                    clients,
                    month_periods,
                    amount_map,
                    include_grand_total=False,
                )
                cls._write_invoice_report_styleframe_sheet(
                    writer,
                    cls._safe_invoice_report_sheet_title(
                        cls._invoice_report_month_label(*month_key)
                    ),
                    headers,
                    cls._append_invoice_report_item_blocks(
                        data_rows,
                        headers,
                        clients,
                        item_rows,
                        periods=month_periods,
                    ),
                )
                for week in range(1, 5):
                    week_periods = [
                        period for period in month_periods if period[2] == week
                    ]
                    if not week_periods:
                        continue
                    headers, data_rows = cls._get_invoice_report_pivot_sheet_data(
                        clients,
                        week_periods,
                        amount_map,
                        include_grand_total=False,
                        include_month_totals=False,
                    )
                    cls._write_invoice_report_styleframe_sheet(
                        writer,
                        cls._safe_invoice_report_sheet_title(
                            cls._invoice_report_week_sheet_title(
                                month_key[0],
                                month_key[1],
                                week,
                            )
                        ),
                        headers,
                        cls._append_invoice_report_item_blocks(
                            data_rows,
                            headers,
                            clients,
                            item_rows,
                            periods=week_periods,
                        ),
                    )
        return bytes_io.getvalue()

    def _invoice_report_export_kwargs(self, request):
        return {
            "request": request,
            "queryset": self.get_invoice_report_export_queryset(request),
            "columns": INVOICE_REPORT_EXPORT_COLUMNS,
            "rename_columns": INVOICE_REPORT_EXPORT_RENAME_COLUMNS,
            "ordered_column": INVOICE_REPORT_EXPORT_COLUMNS,
            "format_types": [self._format_invoice_report_export_value],
            "filename": f"Invoice Report {timezone.now()}",
        }

    @classmethod
    def prepare_invoice_report_pdf_rows(cls, queryset):
        rows = []
        for row in queryset.values(*INVOICE_REPORT_EXPORT_COLUMNS):
            rows.append(
                [
                    row["bill_code"] or "",
                    row["client_name"] or "",
                    row["status"] or "",
                    row["bill_date"] or "",
                    row["due_date"] or "",
                    row["subtotal"] or "",
                    row["tax_total"] or "",
                    row["discount_total"] or "",
                    row["total_amount"] or "",
                ]
            )
        return INVOICE_REPORT_PDF_HEADERS, rows

    @decorators.action(
        methods=["get"],
        detail=False,
        url_path="reports/invoices",
    )
    def get_invoice_report(self, request):
        qs = self.paginate_queryset(self.get_invoice_report_queryset(request))
        return self.get_paginated_response(qs)

    @decorators.action(
        methods=["get"],
        detail=False,
        url_path="reports/invoices/export/xlsx",
    )
    def export_invoice_report_xlsx(self, request):
        rows = list(self.get_invoice_report_xlsx_queryset(request))
        if not rows:
            return HttpResponse("No data to export", status=204)
        item_rows = list(self.get_invoice_report_xlsx_item_queryset(request))

        filename = f"Invoice Report Summary {timezone.now()}.xlsx"
        response = HttpResponse(
            self._build_invoice_report_xlsx(rows, item_rows=item_rows),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response

    @decorators.action(
        methods=["get"],
        detail=False,
        url_path="reports/invoices/export/pdf",
    )
    def export_invoice_report_pdf(self, request):
        queryset = self.get_invoice_report_export_queryset(request)
        headers, rows = self.prepare_invoice_report_pdf_rows(queryset)
        return self.export_pdf(
            request=request,
            template_name="billing/invoice_report.html",
            title="Invoice Report",
            filename=f"Invoice Report {timezone.now()}",
            prepared_export=(headers, rows),
            extra_context={
                "report_title": "INVOICE REPORT",
                "column_widths": INVOICE_REPORT_PDF_COLUMN_WIDTHS,
                "generated_at": format_lfb_readable_datetime(),
                "logo_data_uri": lfb_logo_data_uri(),
                "company_name": LFB_COMPANY_NAME,
                "company_address": LFB_COMPANY_ADDRESS,
                "company_email": LFB_COMPANY_EMAIL,
                "company_phone": LFB_COMPANY_PHONE,
                "company_website": LFB_COMPANY_WEBSITE,
            },
        )


class SalesReportView(viewsets.GenericViewSet, ExportMixin):
    def _apply_sales_report_filters(self, request, qs):
        client = request.query_params.get("client")
        status_param = request.query_params.get("status")
        bill_date_from = request.query_params.get("bill_date_from")
        bill_date_to = request.query_params.get("bill_date_to")
        due_date_from = request.query_params.get("due_date_from")
        due_date_to = request.query_params.get("due_date_to")
        search = request.query_params.get("search", "").strip()
        sales_year = request.query_params.get("sales_year") or request.query_params.get(
            "year"
        )
        sales_month = request.query_params.get(
            "sales_month"
        ) or request.query_params.get("month")
        sales_week = request.query_params.get("sales_week") or request.query_params.get(
            "week"
        )

        if client:
            qs = qs.filter(id=client)
        if status_param:
            qs = qs.filter(bills__status=status_param)
        if bill_date_from:
            qs = qs.filter(bills__bill_date__gte=bill_date_from)
        if bill_date_to:
            qs = qs.filter(bills__bill_date__lte=bill_date_to)
        if due_date_from:
            qs = qs.filter(bills__due_date__gte=due_date_from)
        if due_date_to:
            qs = qs.filter(bills__due_date__lte=due_date_to)
        if sales_year:
            qs = qs.filter(bills__bill_date__year=sales_year)
        if sales_month:
            qs = qs.filter(bills__bill_date__month=sales_month)
        if sales_week:
            qs = qs.filter(
                self._sales_report_month_week_filter(
                    "bills__bill_date",
                    sales_week,
                )
            )
        if search:
            qs = qs.filter(
                Q(name__icontains=search)
                | Q(bills__name__icontains=search)
                | Q(bills__id__icontains=search)
                | Q(bills__project__name__icontains=search)
                | Q(bills__order__code__icontains=search)
            )
        return qs

    def get_sales_report_queryset(self, request):
        qs = ClientUser.objects.filter(bills__bill_date__isnull=False)
        qs = self._apply_sales_report_filters(request, qs)
        return (
            qs.values("id", "name")
            .annotate(
                week=self._sales_report_month_week_case("bills__bill_date"),
                month=F("bills__bill_date__month"),
                year=F("bills__bill_date__year"),
            )
            .values("id", "name", "week", "month", "year")
            .annotate(
                total_invoice_amount=Coalesce(
                    Sum("bills__total_amount"),
                    Value(Decimal("0.00")),
                    output_field=DecimalField(max_digits=18, decimal_places=3),
                ),
                invoice_count=Count("bills", distinct=True),
                bill_ids=ArrayAgg(
                    "bills__id",
                    distinct=True,
                    filter=Q(bills__isnull=False),
                ),
            )
            .filter(total_invoice_amount__gt=0)
            .order_by("year", "month", "week", "name", "id")
        )

    @staticmethod
    def _sales_report_month_week_case(field_name):
        return Case(
            When(**{f"{field_name}__day__lte": 7}, then=Value(1)),
            When(**{f"{field_name}__day__lte": 14}, then=Value(2)),
            When(**{f"{field_name}__day__lte": 21}, then=Value(3)),
            default=Value(4),
            output_field=IntegerField(),
        )

    @staticmethod
    def _sales_report_month_week_filter(field_name, week):
        try:
            week = int(week)
        except (TypeError, ValueError):
            return Q()
        if week == 1:
            return Q(**{f"{field_name}__day__lte": 7})
        if week == 2:
            return Q(
                **{
                    f"{field_name}__day__gte": 8,
                    f"{field_name}__day__lte": 14,
                }
            )
        if week == 3:
            return Q(
                **{
                    f"{field_name}__day__gte": 15,
                    f"{field_name}__day__lte": 21,
                }
            )
        if week == 4:
            return Q(**{f"{field_name}__day__gte": 22})
        return Q()

    @staticmethod
    def _sales_report_item_name_expression(
        parent_name_field,
        product_name_field,
    ):
        parent_prefix = Case(
            When(
                **{f"{parent_name_field}__isnull": False},
                then=Concat(
                    F(parent_name_field),
                    Value(" "),
                    output_field=CharField(),
                ),
            ),
            default=Value(""),
            output_field=CharField(),
        )
        return Concat(
            parent_prefix,
            Coalesce(
                F(product_name_field),
                Value("Item"),
                output_field=CharField(),
            ),
            output_field=CharField(),
        )

    def _get_sales_report_items_by_bill(self, bill_ids):
        if not bill_ids:
            return {}

        direct_order_items = (
            Invoice.objects.filter(
                id__in=bill_ids,
                order__items__isnull=False,
            )
            .annotate(
                bill_id=F("id"),
                order_item_id=F("order__items__id"),
                item_name=self._sales_report_item_name_expression(
                    "order__items__product__parent__name",
                    "order__items__product__name",
                ),
                item_quantity=F("order__items__quantity"),
            )
            .values("bill_id", "order_item_id", "item_name", "item_quantity")
        )
        co_line_items = (
            Invoice.objects.filter(
                id__in=bill_ids,
                customer_order_lines__items__isnull=False,
            )
            .annotate(
                bill_id=F("id"),
                order_item_id=F("customer_order_lines__items__id"),
                item_name=self._sales_report_item_name_expression(
                    "customer_order_lines__items__product__parent__name",
                    "customer_order_lines__items__product__name",
                ),
                item_quantity=F("customer_order_lines__items__quantity"),
            )
            .values("bill_id", "order_item_id", "item_name", "item_quantity")
        )

        rows_by_key = {}
        for row in direct_order_items:
            item_name = (row.get("item_name") or "").strip()
            if item_name:
                key = (
                    row.get("bill_id"),
                    row.get("order_item_id"),
                    item_name,
                    row.get("item_quantity"),
                )
                rows_by_key[key] = {
                    "item_name": item_name,
                    "quantity": row.get("item_quantity") or "",
                }

        for row in co_line_items:
            item_name = (row.get("item_name") or "").strip()
            if item_name:
                key = (
                    row.get("bill_id"),
                    row.get("order_item_id"),
                    item_name,
                    row.get("item_quantity"),
                )
                rows_by_key.setdefault(
                    key,
                    {
                        "item_name": item_name,
                        "quantity": row.get("item_quantity") or "",
                    },
                )

        items_by_bill = defaultdict(list)
        for bill_id, order_item_id, item_name, quantity in sorted(
            rows_by_key,
            key=lambda key: (key[0] or 0, key[1] or 0, key[2], key[3] or 0),
        ):
            items_by_bill[bill_id].append(
                rows_by_key[(bill_id, order_item_id, item_name, quantity)]
            )
        return items_by_bill

    def get_sales_report_rows(self, request):
        rows = list(self.get_sales_report_queryset(request))
        bill_ids = {
            bill_id
            for row in rows
            for bill_id in (row.get("bill_ids") or [])
            if bill_id
        }
        items_by_bill = self._get_sales_report_items_by_bill(bill_ids)

        for row in rows:
            row_bill_ids = sorted(
                bill_id for bill_id in (row.pop("bill_ids") or []) if bill_id
            )
            items = []
            for bill_id in row_bill_ids:
                items.extend(items_by_bill.get(bill_id, []))
            row["client_id"] = row.pop("id")
            row["client_name"] = row.pop("name") or f"Client {row['client_id']}"
            row["items"] = items
        return rows

    @staticmethod
    def _sales_report_decimal(value):
        if value is None:
            return Decimal("0.00")
        if isinstance(value, Decimal):
            return value
        return Decimal(str(value))

    @classmethod
    def _sales_report_usd(cls, value):
        value = cls._sales_report_decimal(value)
        if not value:
            return ""
        return f"$ {format_money(value)}"

    @classmethod
    def prepare_sales_report_pdf_rows(cls, rows):
        pdf_rows = []
        for row in rows:
            items = [
                f"{item.get('item_name')} {item.get('quantity')}".strip()
                for item in (row.get("items") or [])
                if item.get("item_name")
            ]
            pdf_rows.append(
                [
                    row.get("week") or "",
                    row.get("month") or "",
                    row.get("year") or "",
                    row.get("client_name") or "",
                    row.get("invoice_count") or "",
                    cls._sales_report_usd(row.get("total_invoice_amount")),
                    ", ".join(items),
                ]
            )
        return SALES_REPORT_PDF_HEADERS, pdf_rows

    @staticmethod
    def _safe_sales_report_sheet_name(title):
        cleaned = "".join("_" if char in "[]:*?/\\" else char for char in title)
        return (cleaned or "Sheet")[:31]

    @classmethod
    def _sales_report_sheet_name(cls, key):
        week, month, year = key
        try:
            month_label = month_name[int(month)].lower()
        except (TypeError, ValueError, IndexError):
            month_label = str(month or "month").lower()
        return cls._safe_sales_report_sheet_name(f"w{int(week)}_{month_label}_{year}")

    @staticmethod
    def _sales_report_table_display_name(sheet, kind, record_id, seq):
        raw = f"T_{sheet}_{kind}_{record_id}_{seq}"
        name = re.sub(r"[^A-Za-z0-9_]", "_", raw)
        if not name or not name[0].isalpha():
            name = f"T_{name}"
        return name[:255]

    @staticmethod
    def _add_sales_report_table(ws, startrow, nrows, ncols, display_name):
        min_row = startrow + 1
        max_row = startrow + nrows
        ref = f"{get_column_letter(1)}{min_row}:{get_column_letter(ncols)}{max_row}"
        table = Table(displayName=display_name, ref=ref)
        table.tableStyleInfo = SALES_REPORT_TABLE_STYLE
        ws.add_table(table)

    @staticmethod
    def _format_sales_report_currency_in_meta(ws, startrow, nrows):
        for offset in range(2, nrows + 1):
            row = startrow + offset
            if ws.cell(row=row, column=1).value == "total_invoice_amount":
                ws.cell(row=row, column=2).number_format = SALES_REPORT_CURRENCY_FORMAT

    @staticmethod
    def _autofit_sales_report_columns(ws, max_width=60):
        for row in ws.iter_rows():
            for cell in row:
                cell.alignment = Alignment(vertical="top", wrap_text=True)

        for col_idx in range(1, ws.max_column + 1):
            letter = get_column_letter(col_idx)
            max_len = 0
            for row in range(1, ws.max_row + 1):
                value = ws.cell(row=row, column=col_idx).value
                if value is not None:
                    max_len = max(max_len, len(str(value)))
            ws.column_dimensions[letter].width = min(
                max(max_len + 2, 10),
                max_width,
            )

    @classmethod
    def _build_sales_report_xlsx(cls, rows):
        try:
            import pandas as pd
        except ImportError as exc:
            raise ImportError("Sales report XLSX export requires pandas.") from exc

        df = pd.DataFrame(rows)
        bytes_io = io.BytesIO()
        table_seq = 0

        def next_table_name(sheet, kind, record_id):
            nonlocal table_seq
            table_seq += 1
            return cls._sales_report_table_display_name(
                sheet,
                kind,
                record_id,
                table_seq,
            )

        with pd.ExcelWriter(bytes_io, engine="openpyxl") as writer:
            for key, group_df in df.groupby(["week", "month", "year"], sort=True):
                sheet = cls._sales_report_sheet_name(key)
                startrow = 0

                pd.DataFrame(
                    [
                        {
                            "Period": (
                                f"Week {int(key[0])} / "
                                f"Month {int(key[1])} / Year {int(key[2])}"
                            )
                        }
                    ]
                ).to_excel(writer, sheet_name=sheet, startrow=startrow, index=False)
                startrow += 3

                ws = writer.sheets[sheet]
                period_cell = ws.cell(row=1, column=1)
                period_cell.font = Font(bold=True, size=12)
                ws.freeze_panes = "A4"

                sorted_group_df = group_df.sort_values(
                    ["client_name", "client_id"],
                    kind="stable",
                )
                for record in sorted_group_df.to_dict(orient="records"):
                    client_name = record.get("client_name") or (
                        f"Client {record.get('client_id')}"
                    )
                    record_id = record.get("client_id")

                    title_cell = ws.cell(row=startrow + 1, column=1)
                    title_cell.value = f"Client: {client_name}"
                    title_cell.font = Font(bold=True)
                    startrow += 1

                    meta = pd.DataFrame(
                        [
                            {"Field": "client_name", "Value": client_name},
                            {"Field": "client_id", "Value": record_id},
                            {
                                "Field": "invoice_count",
                                "Value": int(record.get("invoice_count") or 0),
                            },
                            {
                                "Field": "total_invoice_amount",
                                "Value": float(
                                    cls._sales_report_decimal(
                                        record.get("total_invoice_amount")
                                    )
                                ),
                            },
                        ]
                    )
                    meta_start = startrow
                    meta.to_excel(
                        writer,
                        sheet_name=sheet,
                        startrow=startrow,
                        index=False,
                    )
                    meta_nrows = len(meta) + 1
                    cls._add_sales_report_table(
                        ws,
                        meta_start,
                        meta_nrows,
                        2,
                        next_table_name(sheet, "meta", record_id),
                    )
                    cls._format_sales_report_currency_in_meta(
                        ws,
                        meta_start,
                        meta_nrows,
                    )
                    startrow += len(meta) + 2

                    items = [
                        item
                        for item in (record.get("items") or [])
                        if item.get("item_name")
                    ]
                    if items:
                        items_start = startrow
                        pd.DataFrame(
                            [
                                {
                                    "Item Name": item.get("item_name") or "",
                                    "Qty": item.get("quantity") or "",
                                }
                                for item in items
                            ]
                        ).to_excel(
                            writer,
                            sheet_name=sheet,
                            startrow=startrow,
                            index=False,
                        )
                        items_nrows = len(items) + 1
                        cls._add_sales_report_table(
                            ws,
                            items_start,
                            items_nrows,
                            2,
                            next_table_name(sheet, "items", record_id),
                        )
                        startrow += len(items) + 2
                    else:
                        startrow += 1

                    startrow += 1

                cls._autofit_sales_report_columns(ws)

        return bytes_io.getvalue()

    @decorators.action(
        methods=["get"],
        detail=False,
        url_path="reports/sales",
    )
    def get_sales_report(self, request):
        rows = self.get_sales_report_rows(request)
        page = self.paginate_queryset(rows)
        if page is not None:
            return self.get_paginated_response(page)
        return Response(rows)

    @decorators.action(
        methods=["get"],
        detail=False,
        url_path="reports/sales/export/xlsx",
    )
    def export_sales_report_xlsx(self, request):
        rows = self.get_sales_report_rows(request)
        if not rows:
            return HttpResponse("No data to export", status=204)
        try:
            workbook = self._build_sales_report_xlsx(rows)
        except ImportError:
            return HttpResponse(
                "Sales report XLSX export requires pandas. Run: uv sync",
                status=503,
            )

        filename = f"Sales Report {timezone.now()}.xlsx"
        response = HttpResponse(
            workbook,
            content_type=(
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            ),
        )
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response

    @decorators.action(
        methods=["get"],
        detail=False,
        url_path="reports/sales/export/pdf",
    )
    def export_sales_report_pdf(self, request):
        headers, rows = self.prepare_sales_report_pdf_rows(
            self.get_sales_report_rows(request)
        )
        return self.export_pdf(
            request=request,
            template_name="billing/invoice_report.html",
            title="Sales Report",
            filename=f"Sales Report {timezone.now()}",
            prepared_export=(headers, rows),
            extra_context={
                "report_title": "SALES REPORT",
                "column_widths": SALES_REPORT_PDF_COLUMN_WIDTHS,
                "generated_at": format_lfb_readable_datetime(),
                "logo_data_uri": lfb_logo_data_uri(),
                "company_name": LFB_COMPANY_NAME,
                "company_address": LFB_COMPANY_ADDRESS,
                "company_email": LFB_COMPANY_EMAIL,
                "company_phone": LFB_COMPANY_PHONE,
                "company_website": LFB_COMPANY_WEBSITE,
            },
        )
