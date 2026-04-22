from datetime import timedelta
from decimal import Decimal
import logging
import os
from urllib.parse import urljoin

from django.core.cache import cache
from django.db import transaction
from django.db.models import (
    Case,
    DecimalField,
    ExpressionWrapper,
    F,
    FloatField,
    Func,
    OuterRef,
    Prefetch,
    Q,
    Subquery,
    Sum,
    Value,
    When,
    QuerySet,
    CharField,
)
from django.db.models.functions import (
    Coalesce,
    Extract,
    JSONObject,
    Round,
    Concat,
    Cast,
)
from django.shortcuts import redirect
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from quickbooks.exceptions import QuickbooksException
from rest_framework import decorators, generics, parsers, response, status, viewsets
from rest_framework import decorators, status, viewsets
from rest_framework import response
from rest_framework.exceptions import ValidationError
from rest_framework.parsers import JSONParser
from rest_framework.parsers import JSONParser
from rest_framework.response import Response

from ai_agents.services.general_invoice_extractor import GeneralInvoiceExtractionService
from app.utils.pagination import DummyPagination
from app.utils.parsers import CloudEventsJSONParser
from app.utils.parsers import CloudEventsJSONParser
from app.utils.views import BaseModelViewSet
from app.utils.views import BaseListView, BaseModelViewSet
from app.utils.mixins.idempotency import IdempotencyMixin, idempotent
from rest_framework.response import Response
from billing.constants import BillStatusChoices
from billing.filters import (
    BillableProjectFilterSet,
    BillableTaskFilterSet,
    InvoiceAssetFilterSet,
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
    POItemServiceLinkSerializer,
    PayableBillSerializer,
)
from client.models import OrderItem
from project.constants import ProjectProposalStatusChoices, ProjectStatusChoices
from project.models import Project
from project.models.task import Task
from purchase_order.constants import VendorTypeChoices
from purchase_order.models import (
    OrderItem as POItem,
    OrderItem as PurchaseOrderItem,
    OrderVendorService,
    Order as POOrder,
)
from purchase_order.views.order import OrderVendorServiceSerializer
from django.contrib.postgres.aggregates import ArrayAgg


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


class InvoiceViewSet(IdempotencyMixin, BaseModelViewSet):
    queryset = Invoice.objects.all().annotate(amount_paid=Sum("payments__amount"))

    action_serializers = {
        "list": InvoiceListSerializer,
        "get_project_co_items": BillableOrderItemSerializer,
        "cl_payments": InvoicePaymentSerializer,  # create/list payments
        "update_status": InvoiceUpdateStatusSerializer,
    }
    serializer_class = InvoiceSerializer
    idempotent_actions = ["create"]  # only create action is idempotent.

    def get_queryset(self):
        if not self.action == "list":
            return (
                super()
                .get_queryset()
                .prefetch_related(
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
            )
        return super().get_queryset()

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
        if not invoice.status == BillStatusChoices.APPROVED or not invoice.approved_at:
            raise ValidationError("Please approve the invoice")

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
            )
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
            .values(
                "id",
                "_name",
                "code",
                "client_info",
                "related_tasks",
                "type",
                "amount",
                "status",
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
        ).values(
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

        # queryset = (
        #     Task.objects.filter(
        #         # purchase_order__isnull=False,
        #         is_billable=True,
        #         invoice_task_line__isnull=True,
        #     )
        #     .alias(
        #         total_elapsed_time=(
        #             Sum(
        #                 "timer_elapsed",
        #                 filter=Q(is_timer_running=False) & Q(is_timer_billable=True),
        #                 default=timedelta(0),
        #             )
        #         ),
        #         total_subtask_elapsed_time=(
        #             Sum(
        #                 "subtasks__timer_elapsed",
        #                 filter=Q(subtasks__is_timer_running=False)
        #                 & Q(is_timer_billable=True),
        #                 # & Q(subtasks__is_timer_billable=True),
        #                 default=timedelta(0),
        #             )
        #         ),
        #         total_revision_elapsed_time=(
        #             Sum(
        #                 "revisions__timer_elapsed",
        #                 filter=Q(revisions__is_timer_running=False)
        #                 & Q(is_timer_billable=True),
        #                 # & Q(revisions__is_timer_billable=True),
        #                 default=timedelta(0),
        #             )
        #         ),
        #         total_duration=F("total_elapsed_time")
        #         + F("total_subtask_elapsed_time")
        #         + F("total_revision_elapsed_time"),
        #         total_elapsed_hour=Round(
        #             ExpressionWrapper(
        #                 Extract("total_duration", "epoch") / (3600.0),
        #                 output_field=FloatField(),
        #             ),
        #             2,
        #         ),
        #         co_items_total=Subquery(
        #             PurchaseOrderItem.objects.filter(
        #                 client_order_item__order=OuterRef("customer_order"),
        #                 order__vendor__vendor_type=VendorTypeChoices.PRODUCT,
        #             )
        #             .order_by()
        #             .values("client_order_item__order")
        #             .annotate(total=(Sum("amount", default=Decimal(0))))
        #             .values("total")[:1],
        #         ),
        #         co_services_total=Subquery(
        #             OrderVendorService.objects.filter(
        #                 customer_order=OuterRef("customer_order"),
        #             )
        #             .values("customer_order")
        #             .annotate(total=Sum("amount", default=Decimal(0)))
        #             .values("total")[:1]
        #         ),
        #     )
        #     .annotate(
        #         amt_total_product=Coalesce(F("co_items_total"), Decimal(0)),
        #         amt_total_service=Coalesce(F("co_services_total"), Decimal(0)),
        #         amt_total_time=ExpressionWrapper(
        #             F("total_elapsed_hour") * F("project__hourly_rate"),
        #             output_field=DecimalField(),
        #         ),
        #         amt_total_shipping=Coalesce(F("shipment__amount"), Decimal(0))
        #         + Coalesce(
        #             F("purchase_order__shipping_cost"), Decimal(0)
        #         ),  # total shipping from both purchase order and shipping as both can be billed to client
        #         amt_total_tax=Coalesce(F("purchase_order__tax_amount"), Decimal(0))
        #         + Coalesce(
        #             F("shipment__tax_amount"), Decimal(0)
        #         ),  # total tax from both purchase order and shipping as both can be billed to client
        #         subtotal=Round(
        #             F("amt_total_product")
        #             + F("amt_total_service")
        #             + F("amt_total_time")
        #             + F("amt_total_shipping")
        #             + F("amt_total_tax"),
        #             2,
        #         ),
        #         time_tracking=JSONObject(
        #             elapsed_hours=F("total_elapsed_hour"),
        #             hourly_rate=F("project__hourly_rate"),
        #         ),
        #         _purchase_order=Case(
        #             When(
        #                 purchase_order__isnull=False,
        #                 then=JSONObject(
        #                     id=F("purchase_order__id"),
        #                     code=F("purchase_order__code"),
        #                     vendor_name=F("purchase_order__vendor__name"),
        #                     vendor_type=F("purchase_order__vendor__vendor_type"),
        #                     subtotal=Round(
        #                         F("amt_total_product")
        #                         + F("amt_total_service")
        #                         + F("purchase_order__shipping_cost"),
        #                         # + F("amt_total_tax"),
        #                         2,
        #                     ),
        #                     shipping_cost=F("purchase_order__shipping_cost"),
        #                     tax_amount=F("purchase_order__tax_amount"),
        #                     amount=Round(
        #                         F("amt_total_product")
        #                         + F("amt_total_service")
        #                         + F("purchase_order__shipping_cost")
        #                         + F("amt_total_tax"),
        #                         2,
        #                     ),
        #                 ),
        #             ),
        #         ),
        #         _customer_order=Case(
        #             When(
        #                 customer_order__isnull=False,
        #                 then=JSONObject(id=F("customer_order_id")),
        #             )
        #         ),
        #         shipping=Case(
        #             When(
        #                 shipment__isnull=False,
        #                 then=JSONObject(
        #                     id=F("shipment_id"),
        #                     ship_via=F("shipment__ship_via"),
        #                     tracking_number=F("shipment__tracking_number"),
        #                     subtotal=F("shipment__subtotal"),
        #                     tax_amount=F("shipment__tax_amount"),
        #                     amount=F("shipment__amount"),
        #                 ),
        #             ),
        #             default=Value(None),
        #         ),
        #     )
        #     .values(
        #         "id",
        #         "name",
        #         "amt_total_product",
        #         "amt_total_service",
        #         "amt_total_time",
        #         "amt_total_shipping",
        #         "amt_total_tax",
        #         "subtotal",
        #         "time_tracking",
        #         "project",
        #         "shipping",
        #         "_purchase_order",
        #         "_customer_order",
        #     )
        # )

        queryset = (
            Task.objects.filter(
                # purchase_order__isnull=False,
                is_billable=True,
                invoice_task_line__isnull=True,
            )
            .alias(
                total_elapsed_time=Sum(
                    "timer_elapsed",
                    filter=Q(is_timer_running=False) & Q(is_timer_billable=True),
                    default=timedelta(0),
                ),
                total_subtask_elapsed_time=Sum(
                    "subtasks__timer_elapsed",
                    filter=Q(subtasks__is_timer_running=False)
                    & Q(is_timer_billable=True),
                    default=timedelta(0),
                ),
                total_revision_elapsed_time=Sum(
                    "revisions__timer_elapsed",
                    filter=Q(revisions__is_timer_running=False)
                    & Q(is_timer_billable=True),
                    default=timedelta(0),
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
                    output_field=DecimalField(max_digits=16, decimal_places=2),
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
