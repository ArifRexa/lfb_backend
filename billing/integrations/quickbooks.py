from billing.utils import get_po_entries_for_invoice_po_line
from purchase_order.constants import VendorTypeChoices
import os
import time
import mimetypes
import logging
from collections import defaultdict
from typing import Iterator, Literal

from django.core.cache import cache
from intuitlib.client import AuthClient
from intuitlib.enums import Scopes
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
    InvoiceAdditionalFeeLine,
    InvoiceAsset,
    InvoiceCOLine,
    InvoicePayment,
    InvoiceProductLineItem,
    InvoiceTaskLine,
    InvoiceVendorServiceLine,
    ProjectTimeTrackerLine,
    PayableBill,
    InvoicePOLine,
    InvoiceShipmentLine,
)
from user.models import User
from quickbooks.objects import Payment
from quickbooks.objects.vendor import Vendor
from quickbooks.objects.bill import Bill
from quickbooks.objects.detailline import (
    AccountBasedExpenseLine,
    AccountBasedExpenseLineDetail,
)

logger = logging.getLogger(__name__)

qbo_auth_client = None
QBO_AUTH_CACHE_KEY = "billing:qbo:auth_tokens"
QBO_AUTH_CACHE_TIMEOUT_SECONDS = 60 * 60 * 24 * 90


def get_qbo_auth_client():
    global qbo_auth_client
    if qbo_auth_client is None:
        qbo_auth_client = AuthClient(
            client_id=os.getenv("QBO_APP_CLIENT_ID", ""),
            client_secret=os.getenv("QBO_APP_SECRET", ""),
            environment=os.getenv("QBO_APP_ENVIRONMENT", ""),
            redirect_uri=os.getenv("QBO_APP_AUTH_REDIRECT_URI", ""),
        )
    return qbo_auth_client


def _clear_auth_tokens():
    cache.delete(QBO_AUTH_CACHE_KEY)
    auth_client = qbo_auth_client
    if auth_client:
        auth_client.refresh_token = None
        auth_client.access_token = None


def handle_qbo_auth_failure(exc: Exception) -> bool:
    error_message = str(exc).lower()
    auth_failure_markers = (
        "qb auth exception 401",
        "authorization failure",
        "authorizationfault",
        "application authentication failed",
        '"code":"120"',
        "code: 120",
    )
    is_auth_failure = any(marker in error_message for marker in auth_failure_markers)
    if not is_auth_failure:
        return False

    _clear_auth_tokens()
    logger.warning(
        "Detected QBO auth failure during API call; clearing tokens for re-login: %s",
        exc,
    )
    return True


def _get_access_token_expiry_ts() -> int | None:
    auth_client = get_qbo_auth_client()
    expiry = getattr(auth_client, "access_token_expires_at", None)
    if not expiry:
        return None
    if isinstance(expiry, (int, float)):
        return int(expiry)
    if hasattr(expiry, "timestamp"):
        return int(expiry.timestamp())
    return None


def _store_auth_tokens():
    auth_client = get_qbo_auth_client()
    cache.set(
        QBO_AUTH_CACHE_KEY,
        {
            "access_token": auth_client.access_token,
            "refresh_token": auth_client.refresh_token,
            "access_token_expires_at": _get_access_token_expiry_ts(),
            "x_refresh_token_expires_in": getattr(
                auth_client, "x_refresh_token_expires_in", None
            ),
        },
        timeout=QBO_AUTH_CACHE_TIMEOUT_SECONDS,
    )


def _load_auth_tokens():
    auth_client = get_qbo_auth_client()
    cached_tokens = cache.get(QBO_AUTH_CACHE_KEY) or {}

    refresh_token = cached_tokens.get("refresh_token") or os.getenv(
        "QBO_APP_REFRESH_TOKEN"
    )
    access_token = cached_tokens.get("access_token") or os.getenv(
        "QBO_APP_ACCESS_TOKEN"
    )
    access_token_expires_at = cached_tokens.get("access_token_expires_at")

    if refresh_token:
        auth_client.refresh_token = refresh_token

    # Avoid using an already-expired access token from cache.
    if access_token and (
        not access_token_expires_at or int(access_token_expires_at) > int(time.time())
    ):
        auth_client.access_token = access_token


def get_authorization_url(next_url: str | None = None):
    if not os.getenv("QBO_APP_CLIENT_ID") or not os.getenv("QBO_APP_SECRET"):
        logger.error("QBO auth URL requested with missing OAuth credentials.")
        raise ValidationError("QuickBooks integration is not configured.")

    try:
        return get_qbo_auth_client().get_authorization_url(
            [
                Scopes.ACCOUNTING,
                Scopes.OPENID,
                Scopes.PROFILE,
                Scopes.PAYMENT,
            ],
            state_token=next_url,
        )
    except Exception as exc:
        logger.exception("Failed to generate QBO authorization URL: %s", exc)
        raise ValidationError("Failed to initialize QuickBooks authorization.")


def authorize_user(code):
    if not code:
        raise ValidationError("Authorization code is required")

    company_id = os.getenv("QBO_APP_COMPANY_ID")
    if not company_id:
        logger.error("QBO authorize requested with missing company ID.")
        raise ValidationError("QuickBooks company is not configured.")

    try:
        get_qbo_auth_client().get_bearer_token(auth_code=code, realm_id=company_id)
        _store_auth_tokens()
    except Exception as exc:
        _clear_auth_tokens()
        logger.exception("QBO authorization failed while exchanging code: %s", exc)
        raise ValidationError("Failed to authorize QuickBooks account.")


def get_qbo_client():
    company_id = os.getenv("QBO_APP_COMPANY_ID")
    if not company_id:
        logger.warning("QBO client requested but company ID is not configured.")
        return None

    _load_auth_tokens()

    auth_client = get_qbo_auth_client()
    refresh_token = auth_client.refresh_token
    access_token = auth_client.access_token
    if not refresh_token and not access_token:
        return None

    if refresh_token:
        auth_client.refresh_token = refresh_token
    if access_token:
        auth_client.access_token = access_token

    # For long-running listeners (e.g., webhooks), always try refresh-token grant first
    # so we keep a fresh access token and persist the latest rotated refresh token.
    if refresh_token:
        try:
            auth_client.refresh(refresh_token=refresh_token)
            refresh_token = auth_client.refresh_token
            access_token = auth_client.access_token
            _store_auth_tokens()
        except Exception as exc:
            logger.warning("QBO token refresh failed: %s", exc)
            # When token refresh fails, force a clean re-login flow.
            _clear_auth_tokens()
            return None

    if access_token or refresh_token:
        _store_auth_tokens()

    try:
        return QuickBooks(
            auth_client=auth_client,
            refresh_token=refresh_token,
            company_id=company_id,
            environment=os.getenv("QBO_APP_ENVIRONMENT"),
        )
    except Exception as exc:
        _clear_auth_tokens()
        logger.exception("Failed to initialize QBO client: %s", exc)
        return None


def get_item_ref(
    qb_client,
    name,
):
    items = Item.filter(Name=name or "", qb=qb_client)
    if items:
        item = items[0]
        return {"value": item.Id, "name": item.Name}


def build_qbo_product_lines(qb_client, items: Iterator[InvoiceProductLineItem]):
    lines = []
    category_cache = {}
    for item in items:
        amount = item.amount
        description = item.description
        qty = item.quantity
        unit_price = item.unit_price
        product = item.product
        base_product = product.parent if product and product.parent else product
        category = base_product.category if base_product else None

        item_ref = None
        if category:
            if category not in category_cache:
                category_cache[category] = get_item_ref(
                    qb_client=qb_client,
                    name=category,
                )
            item_ref = category_cache[category]

        line = SalesItemLine()
        line.Amount = amount
        line.Description = description
        detail = SalesItemLineDetail()
        detail.Qty = qty
        detail.UnitPrice = unit_price
        if item_ref:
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


def build_qbo_vendor_service_lines(
    qb_client, items: Iterator[InvoiceVendorServiceLine]
):
    lines = []
    for item in items:
        service_name = item.vendor_service.name if item.vendor_service else ""
        if not service_name:
            continue

        line = SalesItemLine()
        line.Amount = item.amount
        line.Description = item.description
        detail = SalesItemLineDetail()
        detail.ItemRef = get_item_ref(qb_client=qb_client, name=service_name)
        detail.Qty = item.quantity
        detail.UnitPrice = item.rate
        line.SalesItemLineDetail = detail
        lines.append(line)
    return lines


def build_qbo_additional_service_lines(
    qb_client, items: Iterator[InvoiceAdditionalFeeLine]
):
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


def build_qbo_project_tracking_lines(
    qb_client, items: Iterator[ProjectTimeTrackerLine]
):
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
        detail.ItemRef = get_item_ref(qb_client=qb_client, name=item.name)
        detail.Qty = 1
        detail.UnitPrice = item.amount
        line.SalesItemLineDetail = detail
        lines.append(line)
    return lines


def build_qbo_po_lines(qb_client, items: Iterator[InvoicePOLine]):
    lines = []

    for item in items:
        # _entries = get_po_entries_for_invoice_po_line(item)
        line = SalesItemLine()
        line.Amount = item.amount
        line.Description = item.description or ""
        detail = SalesItemLineDetail()
        detail.ItemRef = get_item_ref(
            qb_client, get_item_ref(qb_client=qb_client, name=item.name or "")
        )
        detail.Qty = item.quantity
        detail.UnitPrice = item.unit_price
        line.SalesItemLineDetail = detail
        lines.append(line)
    return lines


def build_qbo_co_service_lines(qb_client, items: Iterator[InvoiceCOLine]):
    lines = []

    for item in items:
        line = SalesItemLine()
        line.Amount = item.amount
        line.Description = item.description or item.name

        detail = SalesItemLineDetail()
        item_ref_name = item.name
        if not item_ref_name:
            first_service = item.services.first()
            item_ref_name = first_service.name if first_service else None

        if item_ref_name:
            detail.ItemRef = get_item_ref(qb_client=qb_client, name=item_ref_name)

        detail.Qty = item.quantity
        detail.UnitPrice = item.unit_price
        line.SalesItemLineDetail = detail
        lines.append(line)

    return lines


def build_qbo_shipment_lines(qb_client, items: Iterator[InvoiceShipmentLine]):
    lines = []

    for item in items:
        line = SalesItemLine()
        line.Amount = item.amount
        line.Description = item.description
        detail = SalesItemLineDetail()
        detail.ItemRef = get_item_ref(qb_client, name=item.shipment.ship_via)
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
    instance_billing_address = invoice_instance.billing_address

    lines = (
        build_qbo_product_lines(
            qb_client=qb_client,
            items=invoice_instance.product_lines.select_related(
                "product", "product__parent"
            ).filter(parent__isnull=True),
        )
        + build_qbo_vendor_service_lines(
            qb_client=qb_client,
            items=invoice_instance.vendor_service_lines.select_related("vendor_service")
            .filter(is_active=True)
            .all(),
        )
        + build_qbo_project_tracking_lines(
            qb_client=qb_client,
            items=invoice_instance.project_tracker_lines.filter(is_active=True).all(),
        )
        + build_qbo_additional_service_lines(
            qb_client=qb_client,
            items=invoice_instance.additional_fee_lines.filter(is_active=True).all(),
        )
        + build_qbo_task_lines(
            qb_client=qb_client,
            items=invoice_instance.task_lines.select_related("task")
            .filter(is_active=True)
            .all(),
        )
        + build_qbo_po_lines(
            qb_client=qb_client,
            items=invoice_instance.purchase_order_lines.select_related("purchase_order")
            .filter(is_active=True)
            .all(),
        )
        + build_qbo_co_service_lines(
            qb_client=qb_client,
            items=invoice_instance.customer_order_lines.prefetch_related("services")
            .filter(is_active=True)
            .all(),
        )
        + build_qbo_shipment_lines(
            qb_client=qb_client,
            items=invoice_instance.shipment_lines.filter(is_active=True).all(),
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

    if instance_billing_address:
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

    try:
        invoice.save(qb=qb_client)
    except QuickbooksException as exc:
        logger.exception(
            "Failed to save QBO invoice for local invoice %s: %s",
            getattr(invoice_instance, "id", None),
            exc,
        )
        raise ValidationError("Failed to create invoice in QuickBooks.")
    # if invoice_instance.client and invoice_instance.client.email:
    #     invoice.send(qb=qb_client, send_to=invoice_instance.client.email)

    try:
        attach_invoice_assets_to_qbo(
            qb_client=qb_client, qbo_invoice=invoice, invoice_instance=invoice_instance
        )
    except Exception as exc:
        logger.warning(
            "QBO invoice %s was created but attachments failed for local invoice %s: %s",
            getattr(invoice, "Id", ""),
            getattr(invoice_instance, "id", None),
            exc,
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


def vendor_get_or_create(qb_client, payable_bill: PayableBill) -> Vendor:
    existing_with_same_name = Vendor.filter(
        DisplayName=str(payable_bill.payee), qb=qb_client
    )
    print("Attempting to get or create vendor for bill: ", payable_bill.payee)
    if not existing_with_same_name:
        vendor = Vendor()
        vendor.DisplayName = str(payable_bill.payee)
        try:
            vendor.save(qb=qb_client)
            print("Vendor created successfully: ", vendor.DisplayName)
        except QuickbooksException as e:
            print("Error creating vendor: ", e)
        return vendor
    return existing_with_same_name[0]


def create_qbo_bill(qb_client, payable_bill: PayableBill, expense_account_id: str):

    if not expense_account_id:
        raise ValidationError(
            "Expense account ID is required to create a bill in QuickBooks."
        )

    bill = Bill()

    vendor = vendor_get_or_create(qb_client=qb_client, payable_bill=payable_bill)

    bill.VendorRef = Ref()
    bill.VendorRef.value = vendor.Id

    line_items = payable_bill.line_items
    bill_lines = []
    for line_item in line_items:
        line = AccountBasedExpenseLine()
        line.Amount = line_item.get("amount", 0.00)
        line.Description = line_item.get("description", "")

        line.AccountBasedExpenseLineDetail = AccountBasedExpenseLineDetail()
        line.AccountBasedExpenseLineDetail.AccountRef = Ref()
        line.AccountBasedExpenseLineDetail.AccountRef.value = expense_account_id

        bill_lines.append(line)

    bill.Line = bill_lines
    bill.save(qb=qb_client)
    print(bill.Id)
    return bill
