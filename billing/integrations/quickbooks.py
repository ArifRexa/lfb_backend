import os
import time
import mimetypes
import logging
from collections import defaultdict
from typing import Iterator, List, Literal

from django.core.cache import cache
from intuitlib.client import AuthClient
from intuitlib.enums import Scopes
from pydantic import BaseModel, Field, RootModel
from quickbooks import QuickBooks
from quickbooks.exceptions import QuickbooksException
from quickbooks.objects.base import Ref
from quickbooks.objects.attachable import Attachable, AttachableRef
from quickbooks.objects.customer import Customer
from quickbooks.objects.detailline import (
    DiscountLine,
    DiscountLineDetail,
    SalesItemLineDetail,
)
from quickbooks.objects.invoice import Invoice, SalesItemLine
from quickbooks.objects.item import Item
from quickbooks.objects.tax import TxnTaxDetail
from quickbooks.objects.base import Address

from rest_framework.exceptions import ValidationError

from billing.constants import DiscountTypeChoices
from billing.models import (
    Invoice as InvoiceModel,
    InvoiceAsset,
    InvoicePayment,
    InvoiceTaskLine,
)
from inventory.models import Product
from user.models import User
from quickbooks.objects import Payment

logger = logging.getLogger(__name__)

qbo_auth_client = AuthClient(
    client_id=os.getenv("QBO_APP_CLIENT_ID", ""),
    client_secret=os.getenv("QBO_APP_SECRET", ""),
    environment=os.getenv("QBO_APP_ENVIRONMENT", ""),
    redirect_uri=os.getenv("QBO_APP_AUTH_REDIRECT_URI", ""),
)
QBO_AUTH_CACHE_KEY = "billing:qbo:auth_tokens"
QBO_AUTH_CACHE_TIMEOUT_SECONDS = 60 * 60 * 24 * 90


def _get_access_token_expiry_ts() -> int | None:
    expiry = getattr(qbo_auth_client, "access_token_expires_at", None)
    if not expiry:
        return None
    if isinstance(expiry, (int, float)):
        return int(expiry)
    if hasattr(expiry, "timestamp"):
        return int(expiry.timestamp())
    return None


def _store_auth_tokens():
    cache.set(
        QBO_AUTH_CACHE_KEY,
        {
            "access_token": qbo_auth_client.access_token,
            "refresh_token": qbo_auth_client.refresh_token,
            "access_token_expires_at": _get_access_token_expiry_ts(),
            "x_refresh_token_expires_in": getattr(
                qbo_auth_client, "x_refresh_token_expires_in", None
            ),
        },
        timeout=QBO_AUTH_CACHE_TIMEOUT_SECONDS,
    )


def _load_auth_tokens():
    cached_tokens = cache.get(QBO_AUTH_CACHE_KEY) or {}

    refresh_token = cached_tokens.get("refresh_token") or os.getenv(
        "QBO_APP_REFRESH_TOKEN"
    )
    access_token = cached_tokens.get("access_token") or os.getenv(
        "QBO_APP_ACCESS_TOKEN"
    )
    access_token_expires_at = cached_tokens.get("access_token_expires_at")

    if refresh_token:
        qbo_auth_client.refresh_token = refresh_token

    # Avoid using an already-expired access token from cache.
    if access_token and (
        not access_token_expires_at or int(access_token_expires_at) > int(time.time())
    ):
        qbo_auth_client.access_token = access_token


class ProjectTrackingLineItem(BaseModel):
    project_name: str
    project: int
    elapsed_hour: float
    hourly_rate: float
    amount: float


class ProjectTrackingLineItemList(RootModel[list[ProjectTrackingLineItem]]):
    def __iter__(self):
        return iter(self.root)


class AdditionalServiceLineItem(BaseModel):
    name: str = ""
    amount: float
    quantity: float
    unit_price: float
    description: str = ""


class AdditionalServiceLineItemList(RootModel[list[AdditionalServiceLineItem]]):
    def __iter__(self):
        return iter(self.root)


class VendorServiceLineItem(BaseModel):
    name: str = ""
    amount: float
    vendor_id: int
    service_id: int
    quantity: int = 1
    order_service_id: int | None = None
    description: str = ""
    rate: int | None = None


class VendorServiceLineItemList(RootModel[list[VendorServiceLineItem]]):
    def __iter__(self):
        return iter(self.root)


class ProductLineItem(BaseModel):
    note: str
    is_taxable: bool
    product_id: int
    variant_id: int
    quantity: int
    unit_price: float


class ProductLineItemGroup(BaseModel):
    product_id: int
    note: str
    total_qty: int
    total_amount: float
    avg_price: float
    category: str = ""


class ProductLineItemList(RootModel[list[ProductLineItem]]):
    def grouped_by_product_and_note(self) -> List[ProductLineItemGroup]:

        product_ids = {item.product_id for item in self.root}
        products = Product.objects.filter(id__in=product_ids).only("category")
        product_map = {p.id: p for p in products}

        grouped = defaultdict(
            lambda: {"total_qty": 0, "total_amount": 0.0, "category": ""}
        )

        for item in self.root:
            product = product_map.get(item.product_id)
            if not product:
                continue

            key = (item.product_id, item.note)

            grouped[key]["total_qty"] += item.quantity
            grouped[key]["total_amount"] += item.quantity * item.unit_price
            grouped[key]["category"] = (
                product.category if product.category else "Appareal"
            )

        result = []

        for (product_id, note), values in grouped.items():
            qty = values["total_qty"]
            total = values["total_amount"]

            result.append(
                ProductLineItemGroup(
                    product_id=product_id,
                    note=note,
                    total_qty=qty,
                    total_amount=round(total, 2),
                    avg_price=round(total / qty, 2) if qty else 0,
                    category=values["category"],
                )
            )

        return result


def get_authorization_url(next_url: str | None = None):
    return qbo_auth_client.get_authorization_url(
        [
            Scopes.ACCOUNTING,
            Scopes.OPENID,
            Scopes.PROFILE,
            Scopes.PAYMENT,
        ],
        state_token=next_url,
    )


def authorize_user(code):
    qbo_auth_client.get_bearer_token(
        auth_code=code, realm_id=os.getenv("QBO_APP_COMPANY_ID")
    )
    _store_auth_tokens()


def get_qbo_client():
    company_id = os.getenv("QBO_APP_COMPANY_ID")
    if not company_id:
        return None

    _load_auth_tokens()

    refresh_token = qbo_auth_client.refresh_token
    access_token = qbo_auth_client.access_token
    if not refresh_token and not access_token:
        return None

    if refresh_token:
        qbo_auth_client.refresh_token = refresh_token
    if access_token:
        qbo_auth_client.access_token = access_token

    # For long-running listeners (e.g., webhooks), always try refresh-token grant first
    # so we keep a fresh access token and persist the latest rotated refresh token.
    if refresh_token:
        try:
            qbo_auth_client.refresh(refresh_token=refresh_token)
            refresh_token = qbo_auth_client.refresh_token
            access_token = qbo_auth_client.access_token
            _store_auth_tokens()
        except Exception:
            # If refresh fails but we still have an access token, let QuickBooks SDK try it.
            if not access_token:
                return None

    if access_token or refresh_token:
        _store_auth_tokens()

    return QuickBooks(
        auth_client=qbo_auth_client,
        refresh_token=refresh_token,
        company_id=company_id,
        environment=os.getenv("QBO_APP_ENVIRONMENT"),
    )


def get_item_ref(
    qb_client,
    name,
):
    items = Item.filter(Name=name, qb=qb_client)
    if items:
        item = items[0]
        return {"value": item.Id, "name": item.Name}


def build_qbo_product_lines(grouped_items, qb_client):
    lines = []
    category_cache = {}
    for item in grouped_items:
        if item.category not in category_cache:
            category_cache[item.category] = get_item_ref(
                qb_client=qb_client,
                name=item.category,
                # income_account_id,
            )
        item_ref = category_cache[item.category]

        line = SalesItemLine()
        line.Amount = item.total_amount
        line.Description = item.note
        detail = SalesItemLineDetail()
        detail.Qty = item.total_qty
        detail.UnitPrice = item.avg_price
        detail.ItemRef = item_ref
        line.SalesItemLineDetail = detail
        lines.append(line)

    return lines


def build_qbo_discount_line(invoice_instance: InvoiceModel):
    discount_total = float(invoice_instance.discount_total or 0)
    if discount_total <= 0:
        return None

    line = DiscountLine()
    line.Amount = round(discount_total, 2)
    line.Description = "Discount"

    detail = DiscountLineDetail()
    if invoice_instance.discount_type == DiscountTypeChoices.PERCENTAGE:
        detail.PercentBased = True
        detail.DiscountPercent = float(invoice_instance.discount_value or 0)
    else:
        detail.PercentBased = False

    line.DiscountLineDetail = detail
    return line


def build_qbo_vendor_service_lines(qb_client, items: VendorServiceLineItemList):
    lines = []
    for item in items:
        line = SalesItemLine()
        line.Amount = item.amount
        line.Description = item.description
        detail = SalesItemLineDetail()
        detail.ItemRef = get_item_ref(qb_client=qb_client, name=item.name)
        detail.Qty = item.quantity
        detail.UnitPrice = item.rate or (item.amount / item.quantity)
        line.SalesItemLineDetail = detail
        lines.append(line)
    return lines


def build_qbo_additional_service_lines(qb_client, items: AdditionalServiceLineItemList):
    lines = []
    for item in items:
        line = SalesItemLine()
        line.Amount = item.amount
        line.Description = item.description
        detail = SalesItemLineDetail()
        detail.ItemRef = get_item_ref(qb_client=qb_client, name=item.name)
        detail.Qty = item.quantity
        detail.UnitPrice = item.unit_price
        line.SalesItemLineDetail = detail
        lines.append(line)
    return lines


def build_qbo_project_tracking_lines(qb_client, items: ProjectTrackingLineItemList):
    lines = []
    for item in items:
        line = SalesItemLine()
        line.Amount = item.amount
        line.Description = "Tracked project hours"
        detail = SalesItemLineDetail()
        detail.Qty = item.elapsed_hour
        detail.UnitPrice = item.hourly_rate
        line.SalesItemLineDetail = detail
        lines.append(line)
    return lines


def build_qbo_task_lines(qb_client, items: Iterator[InvoiceTaskLine]):
    lines = []
    for item in items:
        line = SalesItemLine()
        line.Amount = item.amount
        line.Description = item.description
        detail = SalesItemLineDetail()
        detail.ItemRef = get_item_ref(qb_client=qb_client, name=item.task.name)
        detail.Qty = 1
        detail.UnitPrice = item.amount
        line.SalesItemLineDetail = detail
        lines.append(line)
    return lines


def get_us_tax_code_ref(taxable: bool):
    # QBO US expects literal line tax code values: TAX or NON
    return {"value": "TAX" if taxable else "NON"}


def get_or_create_customer_ref(qb_client, user: User):
    """
    user: User instance
    returns: {"value": customer_id, "name": display_name}
    """

    if user.email:
        existing = Customer.filter(PrimaryEmailAddr=user.email, qb=qb_client)

        if existing:
            customer = existing[0]
            return {
                "value": customer.Id,
                "name": customer.DisplayName,
            }

    customer = Customer()

    customer.DisplayName = user.name or user.email
    customer.GivenName = user.name
    customer.PrimaryEmailAddr = {"Address": user.email} if user.email else None
    customer.PrimaryPhone = {"FreeFormNumber": user.phone} if user.phone else None

    try:
        customer.save(qb=qb_client)

    except QuickbooksException:
        # race condition fallback
        existing = Customer.filter(PrimaryEmailAddr=user.email, qb=qb_client)
        if existing:
            customer = existing[0]
        else:
            raise

    return {
        "value": customer.Id,
        "name": customer.DisplayName,
    }


def create_qbo_invoice(qb_client, invoice_instance: InvoiceModel):
    line_items = invoice_instance.line_items
    instance_billing_address = invoice_instance.billing_address

    if not instance_billing_address:
        raise ValidationError("Billing address not set")

    product_line_items = ProductLineItemList(
        line_items.get("products", [])
    ).grouped_by_product_and_note()

    vendor_service_line_items = VendorServiceLineItemList(
        line_items.get("vendor_services", [])
    )

    additional_service_line_items = AdditionalServiceLineItemList(
        line_items.get("additional_services", [])
    )
    project_tracking_line_items = ProjectTrackingLineItemList(
        line_items.get("project_trackings", [])
    )

    lines = (
        build_qbo_product_lines(qb_client=qb_client, grouped_items=product_line_items)
        + build_qbo_vendor_service_lines(
            qb_client=qb_client, items=vendor_service_line_items
        )
        + build_qbo_project_tracking_lines(
            qb_client=qb_client, items=project_tracking_line_items
        )
        + build_qbo_additional_service_lines(
            qb_client=qb_client, items=additional_service_line_items
        )
        + build_qbo_task_lines(
            qb_client=qb_client, items=invoice_instance.task_lines.all()
        )
    )

    has_tax = float(invoice_instance.tax_total or 0) > 0
    taxable_tax_code_ref = get_us_tax_code_ref(taxable=True)
    non_taxable_tax_code_ref = get_us_tax_code_ref(taxable=False)

    for line in lines:
        if not line.Amount:
            continue
        if line.DetailType != "SalesItemLineDetail":
            continue
        line_detail = line.SalesItemLineDetail
        if not line_detail:
            continue
        line_detail.TaxCodeRef = (
            taxable_tax_code_ref if has_tax else non_taxable_tax_code_ref
        )

    discount_line = build_qbo_discount_line(invoice_instance)
    if discount_line:
        lines.append(discount_line)

    invoice = Invoice()

    # # Customer Ref
    invoice.CustomerRef = get_or_create_customer_ref(
        qb_client=qb_client, user=invoice_instance.client
    )

    invoice.CustomerMemo = {"value": invoice_instance.notes}
    if invoice_instance.client and invoice_instance.client.email:
        invoice.BillEmail = {"Address": invoice_instance.client.email}
        invoice.EmailStatus = "NeedToSend"
    invoice.AllowOnlineCreditCardPayment = True
    invoice.AllowOnlineACHPayment = True

    billing_address = Address()

    billing_address.Line1 = instance_billing_address.address_line1
    billing_address.Line2 = instance_billing_address.address_line2
    billing_address.City = instance_billing_address.city
    billing_address.PostalCode = instance_billing_address.postal_code
    billing_address.CountrySubDivisionCode = instance_billing_address.state

    invoice.BillAddr = billing_address
    invoice.DocNumber = invoice_instance.code

    invoice.Line = lines

    invoice.DueDate = str(invoice_instance.due_date)

    txn_tax = TxnTaxDetail()
    txn_tax.TotalTax = round(float(invoice_instance.tax_total or 0), 2)
    txn_tax.TxnTaxCodeRef = (
        taxable_tax_code_ref if has_tax else non_taxable_tax_code_ref
    )

    invoice.TxnTaxDetail = txn_tax
    invoice.GlobalTaxCalculation = "TaxExcluded"

    invoice.save(qb=qb_client)
    # if invoice_instance.client and invoice_instance.client.email:
    #     invoice.send(qb=qb_client, send_to=invoice_instance.client.email)

    attach_invoice_assets_to_qbo(
        qb_client=qb_client, qbo_invoice=invoice, invoice_instance=invoice_instance
    )

    return invoice


def _attach_asset_to_qbo_invoice(
    *,
    qb_client,
    qbo_invoice: Invoice,
    invoice_asset: InvoiceAsset,
    include_on_send: bool,
) -> None:
    asset = invoice_asset.asset
    if not asset or not asset.file:
        return

    file_name = os.path.basename(asset.file.name) or f"asset-{asset.id}"
    content_type = mimetypes.guess_type(file_name)[0] or "application/octet-stream"

    attachable_ref = AttachableRef()
    attachable_ref.EntityRef = Ref()
    attachable_ref.EntityRef.type = "Invoice"
    attachable_ref.EntityRef.value = str(qbo_invoice.Id)
    attachable_ref.IncludeOnSend = include_on_send

    attachable = Attachable()
    attachable.FileName = file_name
    attachable.ContentType = content_type
    attachable.AttachableRef = [attachable_ref]

    asset.file.open("rb")
    try:
        attachable._FileBytes = asset.file.read()
    finally:
        asset.file.close()

    attachable.save(qb=qb_client)


def attach_invoice_assets_to_qbo(
    *,
    qb_client,
    qbo_invoice: Invoice,
    invoice_instance: InvoiceModel,
    attachment_scope: Literal["all", "email_only", "non_email_only"] = "all",
) -> dict[str, int]:
    invoice_assets = list(
        InvoiceAsset.objects.select_related("asset")
        .filter(invoice=invoice_instance)
        .order_by("id")
    )
    if attachment_scope == "email_only":
        invoice_assets = [i for i in invoice_assets if i.is_email_attachment]
    elif attachment_scope == "non_email_only":
        invoice_assets = [i for i in invoice_assets if not i.is_email_attachment]

    uploaded_count = 0
    failed_count = 0

    for invoice_asset in invoice_assets:
        try:
            _attach_asset_to_qbo_invoice(
                qb_client=qb_client,
                qbo_invoice=qbo_invoice,
                invoice_asset=invoice_asset,
                include_on_send=invoice_asset.is_email_attachment,
            )
            uploaded_count += 1
        except Exception as exc:
            failed_count += 1
            logger.warning(
                "Failed to attach invoice asset %s to QBO invoice %s: %s",
                invoice_asset.id,
                getattr(qbo_invoice, "Id", ""),
                exc,
            )

    return {"uploaded_count": uploaded_count, "failed_count": failed_count}


def get_qbo_invoice(qb_client, qbo_invoice_id: int) -> Invoice:
    try:
        return Invoice.get(id=qbo_invoice_id, qb=qb_client)
    except Exception:
        raise ValidationError("Object not found")


def execute_qbo_webhook_signal(qb_client, data):
    to_create_invoice_payments = []
    to_update_invoice_payments = []

    for i in data:
        # now = strptime(
        #     i.get("time", ""),
        #     "%Y-%m-%dT%H:%M:%SZ",
        # )
        txn_type = i.get("type", "")
        if txn_type.startswith("qbo.payment"):
            qbo_payment_id = i.get("intuitentityid")
            payment = Payment.get(id=qbo_payment_id, qb=qb_client)
            for line in payment.Line:
                for txn in line.LinkedTxn:
                    if txn.TxnType == "Invoice":
                        if invoice_instance := InvoiceModel.objects.filter(
                            qbo_id=txn.TxnId
                        ).first():
                            invoice_payment = InvoicePayment.objects.filter(
                                invoice=invoice_instance, qbo_id=qbo_payment_id
                            ).first()
                            if txn_type.startswith(
                                "qbo.payment.created"
                            ) or txn_type.startswith("qbo.payment.updated"):
                                if invoice_payment:
                                    invoice_payment.amount = line.Amount
                                    to_update_invoice_payments.append(invoice_payment)
                                else:
                                    to_create_invoice_payments.append(
                                        InvoicePayment(
                                            invoice=invoice_instance,
                                            amount=line.Amount,
                                            qbo_id=txn.TxnId,
                                        )
                                    )
    InvoicePayment.objects.bulk_create(to_create_invoice_payments)
    InvoicePayment.objects.bulk_update(to_update_invoice_payments, ["amount"])
