import os
from collections import defaultdict
from typing import List, Literal

from intuitlib.client import AuthClient
from intuitlib.enums import Scopes
from pydantic import BaseModel, RootModel
from quickbooks.exceptions import QuickbooksException
from quickbooks.objects.base import Ref
from quickbooks.objects.customer import Customer
from quickbooks.objects.detailline import SalesItemLineDetail
from quickbooks.objects.invoice import Invoice, SalesItemLine
from quickbooks.objects.item import Item

from billing.models import Invoice as InvoiceModel
from inventory.models import Product
from user.models import User

qbo_auth_client = AuthClient(
    client_id=os.getenv("QBO_APP_CLIENT_ID"),
    client_secret=os.getenv("QBO_APP_SECRET"),
    environment=os.getenv("QBO_APP_ENVIRONMENT"),
    redirect_uri=os.getenv("QBO_APP_AUTH_REDIRECT_URI"),
)


class ProductLineItem(BaseModel):
    note: str
    is_taxable: bool
    product_id: int
    variant_id: int
    quantity: int
    unit_price: float


class GroupedProductLineItem(BaseModel):
    product_id: int
    note: str
    total_qty: int
    total_amount: float
    avg_price: float
    category: str = ""


class ProductLineItemList(RootModel):
    root: list[ProductLineItem]

    def grouped_by_product_and_note(self) -> List[GroupedProductLineItem]:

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
                GroupedProductLineItem(
                    product_id=product_id,
                    note=note,
                    total_qty=qty,
                    total_amount=round(total, 2),
                    avg_price=round(total / qty, 2) if qty else 0,
                    category=values["category"],
                )
            )

        return result


def get_authorization_url():
    return qbo_auth_client.get_authorization_url(
        [
            Scopes.ACCOUNTING,
            Scopes.OPENID,
            Scopes.PROFILE,
            Scopes.PAYMENT,
        ]
    )


def authorize_user(code):
    qbo_auth_client.get_bearer_token(
        auth_code=code, realm_id=os.getenv("QBO_APP_COMPANY_ID")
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


def create_invoice(qb_client, invoice_instance: InvoiceModel):
    line_items = invoice_instance.line_items

    product_line_items = ProductLineItemList(
        line_items.get("products")
    ).grouped_by_product_and_note()

    lines = build_qbo_product_lines(
        grouped_items=product_line_items,
        qb_client=qb_client,
    )

    invoice = Invoice()

    # # Customer Ref
    invoice.CustomerRef = get_or_create_customer_ref(
        qb_client=qb_client, user=invoice_instance.client
    )

    invoice.Line = lines

    invoice.save(qb=qb_client)

    return invoice
