import purchase_order
from datetime import timedelta

from django_filters import filterset

from app.utils.parsers import CloudEventsJSONParser
import os
from decimal import Decimal
from urllib.parse import urljoin
from rest_framework.parsers import JSONParser
import requests
import uuid
import json
import hashlib
from django.core.cache import cache
from django.db import transaction
from django.db.models import (
    Case,
    F,
    FloatField,
    OuterRef,
    Prefetch,
    Q,
    Subquery,
    Sum,
    Value,
    When,
    ExpressionWrapper,
    DecimalField,
)
from django.db.models.functions import Coalesce, JSONObject, Round, Extract
from django.shortcuts import redirect
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from quickbooks.exceptions import QuickbooksException
from rest_framework import decorators, generics, parsers, response, status, viewsets
from rest_framework.exceptions import APIException, ValidationError
from django.utils import timezone
from ai_agents.services.general_invoice_extractor import GeneralInvoiceExtractionService
from app.utils.pagination import DummyPagination
from app.utils.views import BaseListView, BaseModelViewSet
from billing.constants import BillStatusChoices
from billing.filters import (
    InvoiceAssetFilterSet,
    InvoiceFilterSet,
    PayableBillFilterSet,
    BillableProjectFilterSet,
    BillableTaskFilterSet,
)
from billing.integrations.quickbooks import (
    attach_invoice_assets_to_qbo,
    authorize_user,
    create_qbo_invoice,
    execute_qbo_webhook_signal,
    get_authorization_url,
    get_qbo_client,
    get_qbo_invoice,
    create_qbo_bill,
)
from billing.models import (
    Bill,
    Invoice,
    InvoiceAsset,
    InvoicePayment,
    InvoiceProductLineItem,
    PayableBill,
    QBOWebhookLog,
)
from billing.serializers import (
    BillableOrderItemSerializer,
    BillableProjectSerializer,
    InvoiceAssetSerializer,
    InvoicePaymentSerializer,
    InvoiceSerializer,
    PayableBillSerializer,
    InvoiceStatusUpdateSerializer,
)
from billing.tasks import send_bill_email_task
from client.models import OrderItem
from project.constants import ProjectProposalStatusChoices, ProjectStatusChoices
from project.filters import ProjectFilterSet
from project.models import Project
from project.models.task import Task
from purchase_order.constants import VendorTypeChoices
from purchase_order.models import (
    OrderItem as PurchaseOrderItem,
    Order as PurchaseOrder,
    OrderVendorService,
)
from user.constants import UserRoleChoices
from quickbooks.objects.account import Account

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
            qbo_bill = create_qbo_bill(
                qb_client=qb_client,
                payable_bill=payable_bill,
                expense_account_id=request.query_params.get("expense_account_id"),
            )
            payable_bill.qbo_id = qbo_bill.Id
            payable_bill.status = BillStatusChoices.APPROVED
            payable_bill.save()
            return response.Response(
                {
                    "message": "Payable Bills approved and saved in quickbooks",
                },
                status=status.HTTP_200_OK,
            )
        except QuickbooksException as exc:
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
            raise ValidationError(
                f"QuickBooks sync failed while fetching accounts : {str(exc)}"
            )


class InvoiceViewSet(BaseModelViewSet):
    queryset = (
        Invoice.objects.all()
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
        .annotate(amount_paid=Sum("payments__amount"))
    )
    action_serializers = {
        "get_project_co_items": BillableOrderItemSerializer,
        "cl_payments": InvoicePaymentSerializer,  # create/list payments
        "update_status": InvoiceStatusUpdateSerializer,
    }
    serializer_class = InvoiceSerializer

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
        """Approve a draft bill."""
        invoice: Invoice = self.get_object()
        if invoice.status != BillStatusChoices.DRAFT:
            raise ValidationError("Only draft bills can be approved")
        if invoice.total_amount <= 0:
            raise ValidationError(
                "Cannot approve bill with zero or negative total amount"
            )
        if not invoice.billing_address:
            raise ValidationError("Bill must have billing address to be approved")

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
            invoice.status = BillStatusChoices.APPROVED
            invoice.save()

        except QuickbooksException as exc:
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
            invoice.status = BillStatusChoices.SENT
            invoice.save()

        except QuickbooksException as exc:
            raise ValidationError(f"QuickBooks sync failed: {str(exc)}")

        return response.Response(
            {
                "message": "Invoice sent to client",
                "email_attachments_uploaded": attachment_stats["uploaded_count"],
                "email_attachments_failed": attachment_stats["failed_count"],
            },
            status=status.HTTP_200_OK,
        )

    @decorators.action(methods=["get"], detail=False, url_path="billable-projects")
    def get_billable_projects(self, request, *args, **kwargs):
        queryset = Project.objects.select_related(
            "client",
        ).filter(
            ~Q(client__billing_type="")
            | Q(status=ProjectStatusChoices.BILLABLE)
            | Q(status=ProjectStatusChoices.BILLED)
            | Q(status=ProjectStatusChoices.PAID)
        )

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
        return super().update(request)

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
                total_elapsed_time=(
                    Sum(
                        "timer_elapsed",
                        filter=Q(is_timer_running=False) & Q(is_timer_billable=True),
                        default=timedelta(0),
                    )
                ),
                total_subtask_elapsed_time=(
                    Sum(
                        "subtasks__timer_elapsed",
                        filter=Q(subtasks__is_timer_running=False)
                        & Q(is_timer_billable=True),
                        # & Q(subtasks__is_timer_billable=True),
                        default=timedelta(0),
                    )
                ),
                total_revision_elapsed_time=(
                    Sum(
                        "revisions__timer_elapsed",
                        filter=Q(revisions__is_timer_running=False)
                        & Q(is_timer_billable=True),
                        # & Q(revisions__is_timer_billable=True),
                        default=timedelta(0),
                    )
                ),
                total_duration=F("total_elapsed_time")
                + F("total_subtask_elapsed_time")
                + F("total_revision_elapsed_time"),
                total_elapsed_hour=Round(
                    ExpressionWrapper(
                        Extract("total_duration", "epoch") / (3600.0),
                        output_field=FloatField(),
                    ),
                    2,
                ),
                po_items_total=Subquery(
                    PurchaseOrderItem.objects.filter(
                        order=OuterRef("purchase_order"),
                        order__vendor__vendor_type=VendorTypeChoices.PRODUCT,
                    )
                    .values("order")
                    .annotate(total=(Sum("amount", default=Decimal(0))))
                    .values("total"),
                ),
                po_services_total=Subquery(
                    OrderVendorService.objects.filter(
                        order=OuterRef("purchase_order"),
                    )
                    .values("order")
                    .annotate(total=Sum("amount", default=Decimal(0)))
                    .values("total")
                ),
            )
            .annotate(
                amt_total_product=Coalesce(F("po_items_total"), Decimal(0)),
                amt_total_service=Coalesce(F("po_services_total"), Decimal(0)),
                amt_total_time=ExpressionWrapper(
                    F("total_elapsed_hour") * F("project__hourly_rate"),
                    output_field=DecimalField(),
                ),
                amt_total_shipping=Coalesce(F("shipment__amount"), Decimal(0))
                + Coalesce(
                    F("purchase_order__shipping_cost"), Decimal(0)
                ),  # total shipping from both purchase order and shipping as both can be billed to client
                amt_total_tax=Coalesce(F("purchase_order__tax_amount"), Decimal(0))
                + Coalesce(
                    F("shipment__tax_amount"), Decimal(0)
                ),  # total tax from both purchase order and shipping as both can be billed to client
                subtotal=Round(
                    F("amt_total_product")
                    + F("amt_total_service")
                    + F("amt_total_time")
                    + F("amt_total_shipping")
                    + F("amt_total_tax"),
                    2,
                ),
                time_tracking=JSONObject(
                    elapsed_hours=F("total_elapsed_hour"),
                    hourly_rate=F("project__hourly_rate"),
                ),
                _purchase_order=Case(
                    When(
                        purchase_order__isnull=False,
                        then=JSONObject(
                            id=F("purchase_order__id"),
                            code=F("purchase_order__code"),
                            vendor_name=F("purchase_order__vendor__name"),
                            vendor_type=F("purchase_order__vendor__vendor_type"),
                            subtotal=Round(
                                F("amt_total_product")
                                + F("amt_total_service")
                                + F("purchase_order__shipping_cost"),
                                # + F("amt_total_tax"),
                                2,
                            ),
                            shipping_cost=F("purchase_order__shipping_cost"),
                            tax_amount=F("purchase_order__tax_amount"),
                            amount=Round(
                                F("amt_total_product")
                                + F("amt_total_service")
                                + F("purchase_order__shipping_cost")
                                + F("amt_total_tax"),
                                2,
                            ),
                        ),
                    ),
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
            )
        )
        page = self.paginate_queryset(self.filter_queryset(queryset))

        for item in page:
            item["purchase_order"] = item.pop("_purchase_order", None)

        return self.get_paginated_response(page)
    

# Ideompotent endpoint for invoice.
class IdempotentInvoiceView(generics.GenericAPIView):
    serializer_class = InvoiceSerializer

    idempotency_header = "HTTP_X_IDEMPOTENCY_KEY"
    CACHE_TTL = 60 * 60 * 24  # 24 hours
    LOCK_TTL = 60  # lock timeout (seconds)


    def get_idempotency_key(self, request):
        return (
            request.META.get(self.idempotency_header)
            or request.headers.get("Idempotency-Key")
        )

    def get_cache_key(self, key):
        return f"idempotency:invoice:{key}"

    def get_lock_key(self, key):
        return f"{self.get_cache_key(key)}:lock"

    def get_request_hash(self, data):
        return hashlib.sha256(
            json.dumps(data, sort_keys=True, default=str).encode()
        ).hexdigest()

    @extend_schema(
        request=InvoiceSerializer,
        responses={201: InvoiceSerializer},
        description="Create invoice with idempotency support. Requires Idempotency-Key header.",
    )

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        idem_key = self.get_idempotency_key(request)

        if not idem_key:
            return response.Response(
                {"detail": "Idempotency-Key header is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        cache_key = self.get_cache_key(idem_key)
        lock_key = self.get_lock_key(idem_key)

        request_hash = self.get_request_hash(request.data)

        cached_response = cache.get(cache_key)
        if cached_response:
            if cached_response["request_hash"] != request_hash:
                return response.Response(
                    {
                        "detail": "Request body does not match previous request for this idempotency key"
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

            return response.Response(
                cached_response["data"],
                status=cached_response["status"],
            )

        lock_acquired = cache.add(lock_key, "locked", timeout=self.LOCK_TTL)

        if not lock_acquired:
            return response.Response(
                {"detail": "Request already in progress"},
                status=status.HTTP_409_CONFLICT,
            )

        try:

            serializer = self.get_serializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            invoice = serializer.save()

            response_data = serializer.data

            cache.set(
                cache_key,
                {
                    "request_hash": request_hash,
                    "data": response_data,
                    "status": status.HTTP_201_CREATED,
                },
                timeout=self.CACHE_TTL,
            )

            return response.Response(
                response_data,
                status=status.HTTP_201_CREATED,
            )

        except APIException as e:
            cache.set(
                cache_key,
                {
                    "request_hash": request_hash,
                    "data": e.detail,
                    "status": e.status_code,
                },
                timeout=self.CACHE_TTL,
            )
            raise

        except Exception as e:
            error_data = {"detail": str(e)}

            cache.set(
                cache_key,
                {
                    "request_hash": request_hash,
                    "data": error_data,
                    "status": status.HTTP_500_INTERNAL_SERVER_ERROR,
                },
                timeout=self.CACHE_TTL,
            )
            raise

        finally:
            cache.delete(lock_key)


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
        print(request.data)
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
