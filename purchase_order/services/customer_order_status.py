from __future__ import annotations

from itertools import chain

from client.constants import OrderStatusChoices as COStatusChoices
from client.models import Order as CustomerOrder
from purchase_order.constants import OrderStatusChoices as POStatusChoices
from purchase_order.models import Order, OrderItem, OrderVendorService

FULFILLED_PO_STATUSES = frozenset({POStatusChoices.PROCESSED})
EXCLUDED_PO_STATUSES = frozenset({POStatusChoices.RETURNED})
CO_STATUSES_ELIGIBLE_FOR_PO_RECEIVED = frozenset(
    {
        COStatusChoices.CONFIRMED,
        COStatusChoices.IN_PROGRESS,
        COStatusChoices.IN_DELIVERY,
        COStatusChoices.INCOMPLETE,
    }
)


def get_customer_order_ids_for_po(po: Order) -> set[int]:
    service_co_ids = (
        po.vendor_services.order_by()
        .values_list("customer_order_id", flat=True)
        .distinct()
    )
    item_co_ids = (
        po.items.order_by()
        .values_list("client_order_item__order_id", flat=True)
        .distinct()
    )
    co_ids = {x for x in chain(service_co_ids, item_co_ids) if x is not None}
    if po.sale_order_id:
        co_ids.add(po.sale_order_id)
    return co_ids


def get_purchase_order_ids_for_customer_order(co_id: int) -> set[int]:
    po_ids: set[int] = set()
    po_ids.update(
        OrderVendorService.objects.filter(customer_order_id=co_id)
        .order_by()
        .values_list("order_id", flat=True)
        .distinct()
    )
    po_ids.update(
        OrderItem.objects.filter(client_order_item__order_id=co_id)
        .order_by()
        .values_list("order_id", flat=True)
        .distinct()
    )
    po_ids.update(
        Order.objects.filter(sale_order_id=co_id)
        .order_by()
        .values_list("id", flat=True)
        .distinct()
    )
    return po_ids


def all_purchase_orders_processed_for_customer_order(co_id: int) -> bool:
    po_ids = get_purchase_order_ids_for_customer_order(co_id)
    if not po_ids:
        return False

    relevant_pos = Order.objects.filter(id__in=po_ids).exclude(
        status__in=EXCLUDED_PO_STATUSES
    )
    if not relevant_pos.exists():
        return False

    return not relevant_pos.exclude(status__in=FULFILLED_PO_STATUSES).exists()


def set_customer_order_po_received_if_all_pos_processed(co_id: int) -> bool:
    if not all_purchase_orders_processed_for_customer_order(co_id):
        return False

    if co := CustomerOrder.objects.filter(pk=co_id).first():
        # if co is None or co.status not in CO_STATUSES_ELIGIBLE_FOR_PO_RECEIVED: #TODO: add this check later as we don't follow the flow
        #     return False
        co.status = COStatusChoices.PO_RECEIVED
        co.save(update_fields=["status", "po_received_at"])
        return True
    return False
