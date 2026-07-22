"""Putaway suggestion logic for received packages.

Given a product and a quantity to store, rank warehouse ``Location`` records by
where the stock should go. True 3D bin packing is NP-hard, so this uses the
standard WMS heuristic instead:

1. Dimensional fit: the product's case must physically fit in the location
   (sorted-dimension comparison, which allows rotation).
2. Capacity: enough free volume (with a fill factor, since bins are never
   packed 100%) and weight headroom must remain.
3. Consolidation first: locations already holding the same product rank first.
4. Best fit: among the rest, prefer the tightest remaining space that still
   fits, keeping large locations free for large items.

Locations or products without recorded dimensions degrade gracefully: they are
still suggested (consolidation/default), just without capacity guarantees.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from inventory.models import InventoryLocation, Location, Product

# Bins are never packed to 100%; only this fraction of the volume is usable.
FILL_FACTOR = 0.8


@dataclass
class ItemFootprint:
    """Physical profile of the stock being put away."""

    length: float | None = None
    width: float | None = None
    height: float | None = None
    unit_volume: float | None = None  # cubic inches per single unit
    unit_weight: float | None = None  # pounds per single unit

    @property
    def has_dimensions(self) -> bool:
        return all(
            value is not None and value > 0
            for value in (self.length, self.width, self.height)
        )

    def fits_in(self, location: Location) -> bool | None:
        """Rotation-tolerant fit check; None when either side lacks dims."""
        if not self.has_dimensions or not location.has_dimensions:
            return None
        item_dims = sorted([self.length, self.width, self.height])
        location_dims = sorted(
            [float(location.length), float(location.width), float(location.height)]
        )
        return all(item <= loc for item, loc in zip(item_dims, location_dims))


def _to_float(value) -> float | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return float(value)
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def get_item_footprint(product: Product) -> ItemFootprint:
    """Build the physical profile of a product from ``case_info``.

    Finished-product variants often carry no data of their own, so walk up the
    parent chain (same convention as the receive-shipment weight badge).
    """
    footprint = ItemFootprint()

    candidate = product
    case_info = None
    while candidate is not None:
        if candidate.case_info:
            case_info = candidate.case_info
            break
        candidate = candidate.parent

    if case_info:
        length = _to_float(case_info.get("length"))
        width = _to_float(case_info.get("width"))
        height = _to_float(case_info.get("height"))
        case_quantity = _to_float(case_info.get("quantity")) or 1
        case_weight = _to_float(case_info.get("weight"))

        footprint.length = length
        footprint.width = width
        footprint.height = height
        if length and width and height:
            footprint.unit_volume = (length * width * height) / case_quantity
        if case_weight:
            footprint.unit_weight = case_weight / case_quantity

    if footprint.unit_weight is None:
        candidate = product
        while candidate is not None:
            if candidate.unit_weight is not None:
                footprint.unit_weight = _to_float(candidate.unit_weight)
                break
            candidate = candidate.parent

    return footprint


def _location_usage(inventory_locations) -> dict[int, dict]:
    """Aggregate used volume/weight and stored products per location.

    Computed in Python because unit dimensions live inside the ``case_info``
    JSON of each product; warehouse location counts are small enough for this.
    """
    usage: dict[int, dict] = {}
    for inventory_location in inventory_locations:
        entry = usage.setdefault(
            inventory_location.location_id,
            {"used_volume": 0.0, "used_weight": 0.0, "product_ids": set()},
        )
        quantity = int(inventory_location.quantity or 0)
        entry["product_ids"].add(inventory_location.product_id)
        stored_footprint = get_item_footprint(inventory_location.product)
        if stored_footprint.unit_volume:
            entry["used_volume"] += stored_footprint.unit_volume * quantity
        if stored_footprint.unit_weight:
            entry["used_weight"] += stored_footprint.unit_weight * quantity
    return usage


def suggest_putaway_locations(
    product: Product,
    quantity: int,
    limit: int = 5,
) -> dict:
    """Rank locations for storing ``quantity`` units of ``product``.

    Returns a payload with the computed item footprint and an ordered list of
    location suggestions, best first.
    """
    footprint = get_item_footprint(product)
    required_volume = (
        footprint.unit_volume * quantity if footprint.unit_volume else None
    )
    required_weight = (
        footprint.unit_weight * quantity if footprint.unit_weight else None
    )

    locations = list(Location.objects.all())
    usage = _location_usage(
        InventoryLocation.objects.select_related(
            "product", "product__parent", "product__parent__parent"
        )
    )

    suggestions = []
    for location in locations:
        location_usage = usage.get(location.id, {})
        used_volume = location_usage.get("used_volume", 0.0)
        used_weight = location_usage.get("used_weight", 0.0)
        holds_same_product = product.id in location_usage.get("product_ids", set())

        fits_dimensions = footprint.fits_in(location)

        capacity_volume = location.capacity_volume
        available_volume = None
        has_volume_capacity = None
        if capacity_volume is not None:
            available_volume = capacity_volume * FILL_FACTOR - used_volume
            if required_volume is not None:
                has_volume_capacity = available_volume >= required_volume

        has_weight_capacity = None
        max_weight = _to_float(location.max_weight)
        if max_weight is not None and required_weight is not None:
            has_weight_capacity = (max_weight - used_weight) >= required_weight

        if fits_dimensions is False:
            continue
        if has_volume_capacity is False:
            continue
        if has_weight_capacity is False:
            continue

        reasons = []
        if holds_same_product:
            reasons.append("already stores this product")
        if fits_dimensions:
            reasons.append("case fits location dimensions")
        if has_volume_capacity:
            reasons.append("enough free volume")
        if has_weight_capacity:
            reasons.append("enough weight capacity")
        if fits_dimensions is None or has_volume_capacity is None:
            reasons.append("capacity unverified (missing dimension data)")

        verified = bool(fits_dimensions) and bool(has_volume_capacity)
        suggestions.append(
            {
                "location_id": location.id,
                "location_name": location.name,
                "holds_same_product": holds_same_product,
                "fits_dimensions": fits_dimensions,
                "capacity_volume": capacity_volume,
                "available_volume": available_volume,
                "required_volume": required_volume,
                "has_volume_capacity": has_volume_capacity,
                "has_weight_capacity": has_weight_capacity,
                "verified": verified,
                "reasons": reasons,
                "_sort_key": (
                    0 if holds_same_product else 1,
                    0 if verified else 1,
                    # best fit: tightest remaining space first; unknown last
                    available_volume if available_volume is not None else float("inf"),
                    location.ordering,
                ),
            }
        )

    suggestions.sort(key=lambda item: item.pop("_sort_key"))
    return {
        "product_id": product.id,
        "quantity": quantity,
        "unit_volume": footprint.unit_volume,
        "unit_weight": footprint.unit_weight,
        "required_volume": required_volume,
        "required_weight": required_weight,
        "suggestions": suggestions[:limit],
    }
