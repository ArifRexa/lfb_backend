from collections import defaultdict

from django.utils import timezone

from client.models import Order as COrder
from purchase_order.models import Order as POrder
from purchase_order.models import OrderItem as POItem


def _po_product_and_supplier(co_item):
    product = co_item.product
    if not product:
        return None, None

    parent = product.parent
    is_finished_product = parent is not None and parent.parent is not None
    variant = parent if is_finished_product else product
    style = variant.parent if variant else None
    supplier = style.supplier if style else None
    if not supplier:
        return None, None
    return variant, supplier


def build_draft_pos_from_client_order(order: COrder) -> list[POrder]:
    order_date = timezone.localdate()
    client = getattr(order, "client", None)
    client_name = getattr(client, "name", "") or ""

    task = order.task

    items = order.items.select_related(
        "product__parent__parent",
        "product__parent__supplier",
        "order__client",
    )

    existing_po_suppliers = order.purchase_orders.values_list("vendor_id", flat=True)

    supplier_items = defaultdict(list)
    for co_item in items:
        variant, supplier = _po_product_and_supplier(co_item)
        if not variant or not supplier:
            continue
        if supplier.id in existing_po_suppliers:
            continue
        supplier_items[supplier].append((co_item, variant))

    drafts = []
    for supplier, lines in supplier_items.items():
        name_parts = [supplier.name]
        if client_name:
            name_parts.append(client_name)
        name_parts.append(order_date.strftime("%Y%m%d"))

        po = POrder(
            vendor=supplier,
            sale_order=order,
            order_date=order_date,
            name="PO-" + "-".join(name_parts),
            task=task,
        )
        po_items = []
        for co_item, variant in lines:
            po_item = POItem(
                order=po,
                product=variant,
                quantity=co_item.quantity,
                unit_cost=co_item.unit_cost,
                client_order_item=co_item,
                color=co_item.color or "",
            )
            if client:
                po_item.client = client
            po_items.append(po_item)
        po._items = po_items
        drafts.append(po)
    return drafts
