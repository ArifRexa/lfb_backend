from __future__ import annotations

from django.db import transaction
from django.utils import timezone

from client.constants import ShipmentStatusChoices
from client.models import Order, Shipment, ShipmentItem
from purchase_order.models.receive_shipment import ReceiveShipmentItem
from user.models import Address


def _resolve_ship_to_address(order: Order) -> Address | None:
    if order.ship_to_address_id:
        return order.ship_to_address
    if not order.client_id:
        return None
    return (
        Address.objects.filter(user_id=order.client_id, is_shipping_address=True)
        .order_by("-is_default_shipping_address", "id")
        .first()
    )


def _resolve_lfb_address() -> Address | None:
    return (
        Address.objects.filter(user__isnull=True, is_default_shipping_address=True)
        .order_by("id")
        .first()
    )


def _build_shipment_items(order: Order) -> list[ShipmentItem]:
    return [
        ShipmentItem(
            product_id=co_item.product_id,
            client_order_item_id=co_item.id,
            quantity=co_item.quantity,
            color=co_item.color,
            unit_price=co_item.unit_price,
        )
        for co_item in order.items.all()
    ]


def create_pending_shipment_for_customer_order(order: Order) -> Shipment:
    """
    Create a shipment and line items for a customer order, mirroring
    ShipmentSerializer.create(), then place it on ShipStation.
    """
    shipment_items = _build_shipment_items(order)

    ship_to_address = _resolve_ship_to_address(order)
    ship_from_address = _resolve_lfb_address()

    # if ship_to_address is None or ship_from_address is None:
    #     return None

    with transaction.atomic():
        received_packages = ReceiveShipmentItem.objects.filter(
            purchase_order_item__client_order_item__order_id=order.pk
        ).values_list("packages", flat=True)
        packages = [pkg for packages in received_packages for pkg in packages]
        total_weight = sum(pkg.get("weight", 0) for pkg in packages)
        shipment = Shipment.objects.create(
            order=order,
            client_id=order.client_id,
            ship_to_address=ship_to_address,
            ship_from_address=ship_from_address,
            return_to_address=ship_from_address,
            due_date=order.desired_delivery_date
            if order.desired_delivery_date
            and order.desired_delivery_date > timezone.localdate()
            else None,
            status=ShipmentStatusChoices.PENDING,  # set due date to the desired delivery date if it is in the future
            packages=[pkg for packages in received_packages for pkg in packages],
            total_weight=total_weight,
            end_customer_address=order.end_customer_address,
            custom_items=order.custom_items,
        )
        for item in shipment_items:
            item.shipment = shipment
        ShipmentItem.objects.bulk_create(shipment_items)
    return shipment
