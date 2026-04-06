from django.db.models import Sum
from purchase_order.constants import VendorTypeChoices
from decimal import Decimal
from typing import TypedDict
from billing.models import InvoicePOLine


class POEntryDict(TypedDict):
    name: str
    description: str
    quantity: int | Decimal
    unit_price: Decimal
    amount: Decimal


def get_po_entries_for_invoice_po_line(po_line: InvoicePOLine) -> list[POEntryDict]:
    """
    Return an empty list or a list of dictionaries with these keys:
    `name`, `description`, `quantity`, `unit_price`, and `amount`.
    """
    line_data: list[POEntryDict] = []
    po_shipping_cost = po_line.purchase_order.shipping_cost or Decimal("0")
    po_tax = po_line.purchase_order.tax_amount or Decimal("0")

    item_qty_in_po = (
        po_line.purchase_order.items.aggregate(total_qty=Sum("quantity", default=0))[
            "total_qty"
        ]
        if po_line.purchase_order.vendor.vendor_type == VendorTypeChoices.PRODUCT
        else 0
    )
    service_qty_in_po = (
        po_line.purchase_order.vendor_services.aggregate(total_qty=Sum("quantity"))[
            "total_qty"
        ]
        or 0
    )

    total_qty_in_po = item_qty_in_po + service_qty_in_po
    per_unit_po_extra = (
        ((po_shipping_cost + po_tax) / total_qty_in_po)
        if total_qty_in_po
        else Decimal("0")
    )  # distributing shipping cost and tax amount across items and services in the purchase order on per unit basis, to get a more accurate cost price for the po_line line items.
    # if the vendor type is service then we don't need to consider shipping cost and tax amount as they are not applicable for services.
    selected_po_item_ids = set(po_line.purchase_order_items.values_list("id", flat=True))
    po_items_qs = (
        po_line.purchase_order.items.filter(id__in=selected_po_item_ids)
        if selected_po_item_ids
        else po_line.purchase_order.items.all()
    )

    if po_line.purchase_order.vendor.vendor_type == VendorTypeChoices.PRODUCT:
        for j in po_items_qs:
            quantity = j.quantity or 0
            if quantity == 0:
                continue

            if po_line.markup_type == "percentage":
                per_unit_markup = (
                    (j.unit_cost or Decimal("0"))
                    * Decimal(str(po_line.markup or 0))
                    / Decimal("100")
                )
            else:
                per_unit_markup = Decimal(str(po_line.markup or 0))

            unit_price = (
                (j.unit_cost or Decimal("0")) + per_unit_markup + per_unit_po_extra
            )
            total = quantity * unit_price

            line_data.append(
                {
                    "name": j.product.category or j.product.parent.category,
                    "description": po_line.description,
                    "quantity": quantity,
                    "unit_price": unit_price,
                    "amount": total,
                }
            )

    include_vendor_services = not selected_po_item_ids
    for j in po_line.purchase_order.vendor_services.all() if include_vendor_services else []:
        quantity = j.quantity or 0
        if quantity == 0:
            continue

        if po_line.markup_type == "percentage":
            per_unit_markup = (
                (j.rate or Decimal("0"))
                * Decimal(str(po_line.markup or 0))
                / Decimal("100")
            )
        else:
            per_unit_markup = Decimal(str(po_line.markup or 0))

        unit_price = (j.rate or Decimal("0")) + per_unit_markup + per_unit_po_extra
        total = quantity * unit_price

        line_data.append(
            {
                "name": j.vendor_service.name if j.vendor_service else "",
                "description": po_line.description,
                "quantity": quantity,
                "unit_price": unit_price,
                "amount": total,
            }
        )
    return line_data
