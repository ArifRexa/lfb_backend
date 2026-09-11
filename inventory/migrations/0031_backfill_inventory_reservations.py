"""Backfill location-level InventoryReservation rows from existing data.

- Open restock suggestions: ``items[].quantity_reserved`` -> ``reserved`` rows
- Customer order items on open orders: ``quantity - delivered_quantity`` -> ``reserved``
- Purchase order items with ``received_quantity < quantity`` on non-canceled
  POs: ``incoming`` rows

Then rewrites ``InventoryLocation.quantity_reserved`` / ``quantity_incoming``
from the rows (dropping any Shopify ``committed`` values previously stored in
``quantity_reserved``) and refreshes the ``Product.reserved_quantity`` cache.
"""

from collections import defaultdict

from django.db import migrations
from django.db.models import Sum

ACTIVE_RESTOCK_STATUSES = ("pending", "email_sent", "review", "client_approved")
CO_HOLD_STATUSES = (
    "pending",
    "confirmed",
    "in_progress",
    "in_delivery",
    "incomplete",
    "po_received",
)
PO_CANCELED_STATUSES = ("canceled",)


def _int(value, default=0):
    if value in (None, "", False):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


class _Allocator:
    """Greedy per-product allocator over InventoryLocation rows (in memory)."""

    def __init__(self, InventoryLocation):
        self.InventoryLocation = InventoryLocation
        self._locations = {}
        self._allocated = defaultdict(int)

    def locations_for(self, product_id):
        if product_id not in self._locations:
            rows = list(
                self.InventoryLocation.objects.filter(
                    product_id=product_id
                ).select_related("location")
            )
            rows.sort(
                key=lambda loc: (
                    -int(loc.quantity or 0),
                    loc.location.ordering if loc.location_id else 0,
                    loc.pk,
                )
            )
            self._locations[product_id] = rows
        return self._locations[product_id]

    def allocate(self, product_id, quantity, client_id=None):
        """Return ``[(inventory_location_id, qty), ...]`` (may be short)."""
        result = []
        need = int(quantity)
        rows = self.locations_for(product_id)
        if client_id is not None:
            rows = sorted(
                rows,
                key=lambda loc: (
                    0 if loc.client_id == client_id else (1 if loc.client_id is None else 2)
                ),
            )
        for loc in rows:
            if need <= 0:
                break
            available = int(loc.quantity or 0) - self._allocated[loc.pk]
            if available <= 0:
                continue
            take = min(need, available)
            self._allocated[loc.pk] += take
            need -= take
            result.append((loc.pk, take))
        return result


def backfill(apps, schema_editor):
    InventoryLocation = apps.get_model("inventory", "InventoryLocation")
    InventoryReservation = apps.get_model("inventory", "InventoryReservation")
    Location = apps.get_model("inventory", "Location")
    Product = apps.get_model("inventory", "Product")
    RestockSuggestion = apps.get_model("client", "RestockSuggestion")
    COrderItem = apps.get_model("client", "OrderItem")
    POrderItem = apps.get_model("purchase_order", "OrderItem")

    allocator = _Allocator(InventoryLocation)
    to_create = []

    # 1. Restock suggestion holds --------------------------------------------
    for suggestion in RestockSuggestion.objects.filter(
        status__in=ACTIVE_RESTOCK_STATUSES
    ).only("id", "client_id", "items"):
        if not isinstance(suggestion.items, list):
            continue
        desired = defaultdict(int)
        for row in suggestion.items:
            if not isinstance(row, dict) or row.get("is_active") is False:
                continue
            product_id = _int(row.get("product_id"), None)
            if not product_id:
                continue
            quantity = _int(row.get("quantity_reserved"), None)
            if quantity is None:
                accepted = row.get("quantity_accepted")
                quantity = _int(
                    accepted if accepted is not None else row.get("quantity_suggested")
                )
            if quantity > 0:
                desired[product_id] += quantity
        for product_id, quantity in desired.items():
            for location_id, qty in allocator.allocate(
                product_id, quantity, suggestion.client_id
            ):
                to_create.append(
                    InventoryReservation(
                        inventory_location_id=location_id,
                        product_id=product_id,
                        kind="reserved",
                        quantity=qty,
                        status="active",
                        restock_suggestion_id=suggestion.pk,
                        note="Backfilled from restock suggestion",
                    )
                )

    # 2. Customer order holds -------------------------------------------------
    co_items = COrderItem.objects.filter(
        order__status__in=CO_HOLD_STATUSES, product_id__isnull=False
    ).values_list("id", "product_id", "quantity", "delivered_quantity", "order__client_id")
    for item_id, product_id, quantity, delivered, client_id in co_items:
        desired = max(0, _int(quantity) - _int(delivered))
        if desired <= 0:
            continue
        for location_id, qty in allocator.allocate(product_id, desired, client_id):
            to_create.append(
                InventoryReservation(
                    inventory_location_id=location_id,
                    product_id=product_id,
                    kind="reserved",
                    quantity=qty,
                    status="active",
                    customer_order_item_id=item_id,
                    note="Backfilled from customer order item",
                )
            )

    # 3. Purchase order incoming ----------------------------------------------
    default_location = Location.objects.filter(name="Unassigned").first()
    if default_location is None:
        default_location = Location.objects.create(name="Unassigned")
    created_locations = {}
    po_items = (
        POrderItem.objects.exclude(order__status__in=PO_CANCELED_STATUSES)
        .filter(product_id__isnull=False)
        .values_list(
            "id",
            "product_id",
            "quantity",
            "received_quantity",
            "client_id",
            "order__sale_order__client_id",
        )
    )
    for item_id, product_id, quantity, received, client_id, so_client_id in po_items:
        desired = max(0, _int(quantity) - _int(received))
        if desired <= 0:
            continue
        client_id = client_id or so_client_id
        rows = allocator.locations_for(product_id)
        target = None
        if client_id is not None:
            target = next((r for r in rows if r.client_id == client_id), None)
        if target is None:
            target = next((r for r in rows if r.client_id is None), None)
        if target is None and rows:
            target = rows[0]
        if target is None:
            key = (product_id, client_id)
            if key not in created_locations:
                created_locations[key], _ = InventoryLocation.objects.get_or_create(
                    product_id=product_id,
                    location=default_location,
                    client_id=client_id,
                    defaults={"quantity": 0},
                )
                allocator._locations.pop(product_id, None)
            target = created_locations[key]
        to_create.append(
            InventoryReservation(
                inventory_location_id=target.pk,
                product_id=product_id,
                kind="incoming",
                quantity=desired,
                status="active",
                purchase_order_item_id=item_id,
                note="Backfilled from purchase order item",
            )
        )

    if to_create:
        InventoryReservation.objects.bulk_create(to_create, batch_size=500)

    # 4. Rewrite counters ------------------------------------------------------
    sums = defaultdict(lambda: {"reserved": 0, "incoming": 0})
    for row in (
        InventoryReservation.objects.filter(status="active")
        .values("inventory_location_id", "kind")
        .annotate(total=Sum("quantity"))
    ):
        sums[row["inventory_location_id"]][row["kind"]] = int(row["total"] or 0)

    InventoryLocation.objects.update(quantity_reserved=0, quantity_incoming=0)
    to_update = []
    for location in InventoryLocation.objects.filter(pk__in=list(sums.keys())):
        location.quantity_reserved = sums[location.pk]["reserved"]
        location.quantity_incoming = sums[location.pk]["incoming"]
        to_update.append(location)
    if to_update:
        InventoryLocation.objects.bulk_update(
            to_update, ["quantity_reserved", "quantity_incoming"], batch_size=500
        )

    Product.objects.update(reserved_quantity=0)
    product_totals = (
        InventoryLocation.objects.filter(quantity_reserved__gt=0)
        .values("product_id")
        .annotate(total=Sum("quantity_reserved"))
    )
    for row in product_totals:
        Product.objects.filter(pk=row["product_id"]).update(
            reserved_quantity=int(row["total"] or 0)
        )


def reverse(apps, schema_editor):
    InventoryLocation = apps.get_model("inventory", "InventoryLocation")
    InventoryReservation = apps.get_model("inventory", "InventoryReservation")
    Product = apps.get_model("inventory", "Product")
    RestockSuggestion = apps.get_model("client", "RestockSuggestion")

    InventoryReservation.objects.all().delete()
    InventoryLocation.objects.update(quantity_reserved=0, quantity_incoming=0)

    # Restore the pre-migration product-level cache from restock JSON.
    totals = defaultdict(int)
    for suggestion in RestockSuggestion.objects.filter(
        status__in=ACTIVE_RESTOCK_STATUSES
    ).only("items"):
        for row in suggestion.items or []:
            if not isinstance(row, dict) or row.get("is_active") is False:
                continue
            product_id = _int(row.get("product_id"), None)
            if product_id:
                totals[product_id] += _int(row.get("quantity_reserved"))
    Product.objects.update(reserved_quantity=0)
    for product_id, total in totals.items():
        Product.objects.filter(pk=product_id).update(reserved_quantity=total)


class Migration(migrations.Migration):
    dependencies = [
        ("inventory", "0030_inventoryreservation"),
    ]

    operations = [
        migrations.RunPython(backfill, reverse),
    ]
