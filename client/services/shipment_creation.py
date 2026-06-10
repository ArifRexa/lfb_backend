from __future__ import annotations

from django.db import transaction

from client.constants import ShipmentStatusChoices
from client.models import Order, Shipment, ShipmentItem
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
    return Address.objects.filter(user__isnull=True).order_by("id").first()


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


def place_shipment_on_shipstation(shipment: Shipment) -> bool:
    """
    Submit a shipment to ShipStation by transitioning it to PLACED, which
    triggers Shipment.on_status_placed().
    """
    if shipment.is_shipstation_order and shipment.shipstation_shipment_id:
        return True

    if shipment.status != ShipmentStatusChoices.PLACED:
        shipment.status = ShipmentStatusChoices.PLACED
        shipment.save()
    else:
        shipment.on_status_placed()

    shipment.refresh_from_db()
    return bool(shipment.shipstation_shipment_id)


def create_pending_shipment_for_customer_order(order: Order) -> Shipment | None:
    """
    Create a shipment and line items for a customer order, mirroring
    ShipmentSerializer.create(), then place it on ShipStation.
    """
    if order.shipments.exists():
        return None

    shipment_items = _build_shipment_items(order)
    if not shipment_items:
        return None

    ship_to_address = _resolve_ship_to_address(order)
    ship_from_address = _resolve_lfb_address()
    if ship_to_address is None or ship_from_address is None:
        return None

    with transaction.atomic():
        shipment = Shipment.objects.create(
            order=order,
            client_id=order.client_id,
            ship_to_address=ship_to_address,
            ship_from_address=ship_from_address,
            return_to_address=ship_from_address,
            status=ShipmentStatusChoices.PENDING,
        )
        for item in shipment_items:
            item.shipment = shipment
        ShipmentItem.objects.bulk_create(shipment_items)

    place_shipment_on_shipstation(shipment)
    return shipment
