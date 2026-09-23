"""Write on-hand quantity on ``InventoryLocation`` rows.

StockMovement used to be the only path that mutated location quantities.
Callers now go through these helpers so product totals stay derived from
locations via ``InventoryLocation.save()`` → ``recompute_product_reserved``.
"""

from __future__ import annotations

from rest_framework.exceptions import ValidationError

from inventory.models import InventoryLocation, Location, Product


def _product_id(product: Product | int) -> int:
    return int(getattr(product, "pk", product))


def _location_id(location: Location | int) -> int:
    return int(getattr(location, "pk", location))


def _get_or_create_row(
    product: Product | int,
    location: Location | int,
    **fields,
) -> InventoryLocation:
    product_id = _product_id(product)
    location_id = _location_id(location)
    row = (
        InventoryLocation.objects.select_for_update()
        .filter(product_id=product_id, location_id=location_id)
        .order_by("id")
        .first()
    )
    if row is None:
        create_kwargs = {
            "product_id": product_id,
            "location_id": location_id,
            "quantity": 0,
        }
        if not isinstance(product, int) and getattr(product, "client_id", None):
            create_kwargs["client_id"] = product.client_id
        create_kwargs.update(fields)
        create_kwargs.setdefault("quantity", 0)
        row = InventoryLocation(**create_kwargs)
    elif fields:
        for key, value in fields.items():
            if key == "quantity":
                continue
            setattr(row, key, value)
    return row


def add_on_hand(
    product: Product | int,
    location: Location | int,
    delta: int,
    **fields,
) -> InventoryLocation:
    """Increment (or create) the on-hand row by ``delta``.

    Raises ``ValidationError`` if the result would be negative.
    """
    delta = int(delta or 0)
    row = _get_or_create_row(product, location, **fields)
    new_quantity = int(row.quantity or 0) + delta
    if new_quantity < 0:
        location_name = getattr(getattr(row, "location", None), "name", None) or location
        product_name = getattr(product, "name", None) or product
        raise ValidationError(
            f"Insufficient inventory at location {location_name} "
            f"for product {product_name}."
        )
    row.quantity = new_quantity
    row.save()
    return row


def set_on_hand(
    product: Product | int,
    location: Location | int,
    quantity: int,
    **fields,
) -> InventoryLocation:
    """Set the on-hand row to an absolute ``quantity`` (create if missing)."""
    quantity = int(quantity or 0)
    if quantity < 0:
        raise ValidationError("On-hand quantity cannot be negative.")
    fields = {k: v for k, v in fields.items() if k != "quantity"}
    row = _get_or_create_row(product, location, **fields)
    row.quantity = quantity
    row.save()
    return row
