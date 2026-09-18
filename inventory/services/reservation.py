"""Location-level inventory reservations.

Single write path for ``InventoryReservation`` rows and the derived counters
``InventoryLocation.quantity_reserved`` / ``quantity_incoming`` and the product
cache ``Product.reserved_quantity`` / ``Product.total_quantity``.

Sources (exactly one per row):

- ``restock_suggestion_item`` -> ``client.RestockSuggestionItem`` (kind ``reserved``)
- ``customer_order_item`` -> ``client.OrderItem`` (kind ``reserved``)
- ``purchase_order_item`` -> ``purchase_order.OrderItem`` (kind ``incoming``)

All public functions run inside ``transaction.atomic`` and lock the affected
``InventoryLocation`` rows with ``select_for_update`` so concurrent allocations
cannot oversubscribe a location.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Iterable, Sequence
from typing import Any

from django.db import transaction
from django.db.models import Case, F, IntegerField, OuterRef, Subquery, Sum, Value, When
from django.db.models.functions import Coalesce
from django.utils import timezone

from inventory.constants import ReservationKindChoices, ReservationStatusChoices
from inventory.models import InventoryLocation, InventoryReservation, Location, Product

logger = logging.getLogger(__name__)

SOURCE_FIELDS = InventoryReservation.SOURCE_FIELDS

# Customer-order statuses that keep a hold on stock.
CO_HOLD_STATUSES = frozenset(
    {
        "pending",
        "confirmed",
        "in_progress",
        "in_delivery",
        "incomplete",
        "po_received",
    }
)
CO_FULFILL_STATUSES = frozenset({"delivered", "billed", "paid"})
CO_RELEASE_STATUSES = frozenset({"cancelled"})

PO_CANCELED_STATUSES = frozenset({"canceled"})


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #


def _normalize_source(source: dict[str, Any]) -> tuple[str, int]:
    """Return ``(field_name, pk)`` for exactly one provided source."""
    provided: dict[str, Any] = {}
    for key, value in source.items():
        if value is None:
            continue
        field = key[:-3] if key.endswith("_id") else key
        if field in SOURCE_FIELDS:
            provided[field] = value
    if len(provided) != 1:
        raise ValueError(
            f"Exactly one of {SOURCE_FIELDS} must be provided, got {sorted(provided)}"
        )
    (field, value), = provided.items()
    pk = value if isinstance(value, int) else getattr(value, "pk", None)
    if pk is None:
        raise ValueError(f"{field} has no primary key")
    return field, int(pk)


def _source_filter(source: dict[str, Any]) -> dict[str, int]:
    field, pk = _normalize_source(source)
    return {f"{field}_id": pk}


def _kind_for_source(field: str) -> str:
    if field == "purchase_order_item":
        return ReservationKindChoices.INCOMING
    return ReservationKindChoices.RESERVED


def _location_preference(client_id: int | None):
    """Ordering expression: locations for the client first, then shared ones."""
    if client_id is None:
        return Value(1, output_field=IntegerField())
    return Case(
        When(client_id=client_id, then=Value(0)),
        When(client_id__isnull=True, then=Value(1)),
        default=Value(2),
        output_field=IntegerField(),
    )


def _locked_locations(product_id: int, client_id: int | None) -> list[InventoryLocation]:
    """All locations for the product, locked, best allocation candidates first."""
    # select_for_update cannot be combined with ordering on related tables in a
    # way Postgres accepts for every driver, so order after locking.
    locations = list(
        InventoryLocation.objects.select_for_update(of=("self",))
        .filter(product_id=product_id)
        .select_related("location")
        .annotate(_pref=_location_preference(client_id))
    )
    locations.sort(
        key=lambda loc: (
            loc._pref,
            -(int(loc.quantity or 0) - int(loc.quantity_reserved or 0)),
            loc.location.ordering if loc.location_id else 0,
            loc.pk,
        )
    )
    return locations


def _active_rows(kind: str, product_id: int | None, **source_filter) -> list[InventoryReservation]:
    queryset = InventoryReservation.objects.select_for_update().filter(
        kind=kind,
        status=ReservationStatusChoices.ACTIVE,
        **source_filter,
    )
    if product_id is not None:
        queryset = queryset.filter(product_id=product_id)
    return list(queryset.order_by("id"))


def _close_rows(
    rows: Iterable[InventoryReservation],
    status: str,
    note: str = "",
) -> tuple[set[int], set[int]]:
    """Move rows out of ``active``. Returns (location_ids, product_ids) touched."""
    now = timezone.now()
    location_ids: set[int] = set()
    product_ids: set[int] = set()
    to_update = []
    for row in rows:
        row.status = status
        row.released_at = now
        if note:
            row.note = note[:512]
        to_update.append(row)
        location_ids.add(row.inventory_location_id)
        product_ids.add(row.product_id)
    if to_update:
        InventoryReservation.objects.bulk_update(
            to_update, ["status", "released_at", "note", "updated_at"]
        )
    return location_ids, product_ids


# --------------------------------------------------------------------------- #
# counters
# --------------------------------------------------------------------------- #


@transaction.atomic
def recompute_product_reserved(product_ids: Iterable[int]) -> None:
    """Refresh ``Product.reserved_quantity`` and ``Product.total_quantity``.

    ``reserved_quantity`` = sum of location ``quantity_reserved``.
    ``total_quantity`` = sum of location on-hand ``quantity``.
    """
    product_ids = {int(pk) for pk in product_ids if pk}
    if not product_ids:
        return
    reserved_totals = (
        InventoryLocation.objects.filter(product_id=OuterRef("pk"))
        .values("product_id")
        .annotate(total=Sum("quantity_reserved"))
        .values("total")[:1]
    )
    on_hand_totals = (
        InventoryLocation.objects.filter(product_id=OuterRef("pk"))
        .values("product_id")
        .annotate(total=Sum("quantity"))
        .values("total")[:1]
    )
    Product._base_manager.filter(pk__in=product_ids).update(
        reserved_quantity=Coalesce(
            Subquery(reserved_totals, output_field=IntegerField()), Value(0)
        ),
        total_quantity=Coalesce(
            Subquery(on_hand_totals, output_field=IntegerField()), Value(0)
        ),
    )


@transaction.atomic
def recompute_location_counters(
    location_ids: Iterable[int],
    *,
    product_ids: Iterable[int] | None = None,
) -> None:
    """Rewrite ``quantity_reserved`` / ``quantity_incoming`` from active rows.

    Also refreshes ``Product.reserved_quantity`` and ``Product.total_quantity``
    for the affected products (and any extra ``product_ids`` passed, e.g.
    products whose location was deleted).
    """
    location_ids = {int(pk) for pk in location_ids if pk}
    extra_product_ids = {int(pk) for pk in (product_ids or []) if pk}
    if not location_ids and not extra_product_ids:
        return

    if location_ids:
        sums: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))
        rows = (
            InventoryReservation.objects.filter(
                inventory_location_id__in=location_ids,
                status=ReservationStatusChoices.ACTIVE,
            )
            .values("inventory_location_id", "kind")
            .annotate(total=Sum("quantity"))
        )
        for row in rows:
            sums[row["inventory_location_id"]][row["kind"]] = int(row["total"] or 0)

        locations = list(
            InventoryLocation.objects.select_for_update().filter(pk__in=location_ids)
        )
        to_update = []
        for location in locations:
            reserved = sums[location.pk][ReservationKindChoices.RESERVED]
            incoming = sums[location.pk][ReservationKindChoices.INCOMING]
            if (
                location.quantity_reserved != reserved
                or location.quantity_incoming != incoming
            ):
                location.quantity_reserved = reserved
                location.quantity_incoming = incoming
                to_update.append(location)
            extra_product_ids.add(location.product_id)
        if to_update:
            InventoryLocation.objects.bulk_update(
                to_update,
                fields=["quantity_reserved", "quantity_incoming", "updated_at"],
                update_shopify=False,
            )

    recompute_product_reserved(extra_product_ids)


@transaction.atomic
def set_on_hand_to_zero(product_ids: Iterable[int]) -> None:
    """Zero on-hand at every location of ``product_ids``.

    Reservation rows are left alone, so ``quantity_available`` goes negative
    while holds remain. No-op when nothing is on hand.
    """
    product_ids = {int(pk) for pk in product_ids if pk}
    if not product_ids:
        return
    locations = list(
        InventoryLocation.objects.select_for_update(of=("self",)).filter(
            product_id__in=product_ids
        )
    )
    to_update = []
    for location in locations:
        if int(location.quantity or 0) > 0:
            location.quantity = 0
            to_update.append(location)
    if to_update:
        InventoryLocation.objects.bulk_update(to_update, fields=["quantity"])


# --------------------------------------------------------------------------- #
# reserved (outgoing holds)
# --------------------------------------------------------------------------- #


@transaction.atomic
def set_reserved_quantity(
    product: Product | int,
    desired: int,
    *,
    client_id: int | None = None,
    note: str = "",
    allow_shortfall: bool = True,
    **source,
) -> int:
    """Grow or shrink the hold for ``source`` on ``product`` to ``desired`` units.

    Allocation spreads across the product's ``InventoryLocation`` rows (client
    match first, then most available). When stock is short the hold is capped
    at what is available unless ``allow_shortfall`` is False, in which case a
    ``ValueError`` is raised. Returns the total now held for this source/product.
    """
    product_id = product if isinstance(product, int) else product.pk
    field, source_pk = _normalize_source(source)
    if field == "purchase_order_item":
        raise ValueError("Use sync_incoming_for_po_items for purchase order items")
    source_filter = {f"{field}_id": source_pk}
    desired = max(0, int(desired or 0))

    locations = _locked_locations(product_id, client_id)
    rows = _active_rows(ReservationKindChoices.RESERVED, product_id, **source_filter)
    rows_by_location = {row.inventory_location_id: row for row in rows}
    current = sum(int(row.quantity or 0) for row in rows)
    touched: set[int] = {row.inventory_location_id for row in rows}

    if desired < current:
        excess = current - desired
        # Shrink from the most recently allocated rows first.
        for row in sorted(rows, key=lambda r: r.pk, reverse=True):
            if excess <= 0:
                break
            take = min(excess, int(row.quantity or 0))
            row.quantity -= take
            excess -= take
            if row.quantity <= 0:
                row.delete()
            else:
                row.save(update_fields=["quantity", "updated_at"])
        allocated = desired
    elif desired > current:
        need = desired - current
        allocated_here: dict[int, int] = defaultdict(int)
        for location in locations:
            if need <= 0:
                break
            available = (
                int(location.quantity or 0)
                - int(location.quantity_reserved or 0)
                - allocated_here[location.pk]
            )
            if available <= 0:
                continue
            take = min(need, available)
            allocated_here[location.pk] += take
            need -= take
            touched.add(location.pk)
            if row := rows_by_location.get(location.pk):
                row.quantity += take
                row.save(update_fields=["quantity", "updated_at"])
            else:
                rows_by_location[location.pk] = InventoryReservation.objects.create(
                    inventory_location=location,
                    product_id=product_id,
                    kind=ReservationKindChoices.RESERVED,
                    quantity=take,
                    note=note[:512],
                    **source_filter,
                )
        allocated = desired - need
        if need > 0:
            if not allow_shortfall:
                raise ValueError(
                    f"Insufficient available stock for product {product_id}: "
                    f"wanted {desired}, could hold {allocated}"
                )
            logger.info(
                "Reservation shortfall for product %s (%s=%s): wanted %s, held %s",
                product_id,
                field,
                source_pk,
                desired,
                allocated,
            )
    else:
        allocated = current

    recompute_location_counters(touched, product_ids=[product_id])
    return allocated


@transaction.atomic
def release(note: str = "", **source) -> int:
    """Release every active ``reserved``/``incoming`` row for ``source``."""
    source_filter = _source_filter(source)
    rows = list(
        InventoryReservation.objects.select_for_update().filter(
            status=ReservationStatusChoices.ACTIVE, **source_filter
        )
    )
    location_ids, product_ids = _close_rows(
        rows, ReservationStatusChoices.RELEASED, note
    )
    recompute_location_counters(location_ids, product_ids=product_ids)
    return len(rows)


@transaction.atomic
def fulfill(note: str = "", **source) -> int:
    """Mark every active row for ``source`` as fulfilled (consumed)."""
    source_filter = _source_filter(source)
    rows = list(
        InventoryReservation.objects.select_for_update().filter(
            status=ReservationStatusChoices.ACTIVE, **source_filter
        )
    )
    location_ids, product_ids = _close_rows(
        rows, ReservationStatusChoices.FULFILLED, note
    )
    recompute_location_counters(location_ids, product_ids=product_ids)
    return len(rows)


# --------------------------------------------------------------------------- #
# restock suggestion items
# --------------------------------------------------------------------------- #


@transaction.atomic
def sync_restock_item_reservations(items: Iterable) -> dict[int, int]:
    """Align each ``RestockSuggestionItem``'s hold with its desired quantity.

    Desired is ``item.desired_reserved_quantity`` (0 when inactive, else
    ``quantity_accepted``). Lines without a resolved product cannot hold stock
    and have any existing rows released. The hold is capped at available stock.
    Returns ``{item_id: units_now_held}``.
    """
    held: dict[int, int] = {}
    for item in items:
        if not item.pk:
            continue
        if not item.product_id:
            release(
                restock_suggestion_item=item,
                note="Restock line has no matching product",
            )
            held[item.pk] = 0
            continue
        suggestion = item.restock_suggestion
        held[item.pk] = set_reserved_quantity(
            item.product_id,
            item.desired_reserved_quantity,
            client_id=getattr(suggestion, "client_id", None),
            note=f"Restock suggestion #{item.restock_suggestion_id}",
            restock_suggestion_item=item,
        )
    return held


@transaction.atomic
def release_for_restock_suggestion(restock_suggestion, note: str = "") -> int:
    """Release every active hold on all items of ``restock_suggestion``."""
    rows = list(
        InventoryReservation.objects.select_for_update().filter(
            status=ReservationStatusChoices.ACTIVE,
            restock_suggestion_item__restock_suggestion_id=restock_suggestion.pk,
        )
    )
    location_ids, product_ids = _close_rows(
        rows, ReservationStatusChoices.RELEASED, note
    )
    recompute_location_counters(location_ids, product_ids=product_ids)
    return len(rows)


# --------------------------------------------------------------------------- #
# restock suggestion -> customer order transfer
# --------------------------------------------------------------------------- #


@transaction.atomic
def transfer_restock_to_co(restock_suggestion, co_items: Sequence) -> None:
    """Re-point the suggestion items' active holds onto the created CO items.

    Rows whose product has no CO item are released. Afterwards each CO item's
    hold is aligned to its ordered quantity (grows/shrinks as needed).
    """
    items_by_product = {}
    for item in co_items:
        items_by_product.setdefault(item.product_id, item)

    rows = list(
        InventoryReservation.objects.select_for_update()
        .filter(
            kind=ReservationKindChoices.RESERVED,
            status=ReservationStatusChoices.ACTIVE,
            restock_suggestion_item__restock_suggestion_id=restock_suggestion.pk,
        )
        .order_by("id")
    )
    touched: set[int] = set()
    product_ids: set[int] = set()
    orphans: list[InventoryReservation] = []
    for row in rows:
        item = items_by_product.get(row.product_id)
        if item is None:
            orphans.append(row)
            continue
        existing = (
            InventoryReservation.objects.select_for_update()
            .filter(
                customer_order_item_id=item.pk,
                product_id=row.product_id,
                inventory_location_id=row.inventory_location_id,
                kind=ReservationKindChoices.RESERVED,
                status=ReservationStatusChoices.ACTIVE,
            )
            .first()
        )
        if existing:
            existing.quantity += row.quantity
            existing.save(update_fields=["quantity", "updated_at"])
            row.delete()
        else:
            row.restock_suggestion_item = None
            row.customer_order_item = item
            row.note = f"Transferred from restock suggestion #{restock_suggestion.pk}"
            row.save(
                update_fields=[
                    "restock_suggestion_item",
                    "customer_order_item",
                    "note",
                    "updated_at",
                ]
            )
        touched.add(row.inventory_location_id)
        product_ids.add(row.product_id)

    if orphans:
        loc_ids, prod_ids = _close_rows(
            orphans,
            ReservationStatusChoices.RELEASED,
            "Released on restock approval (no matching CO item)",
        )
        touched |= loc_ids
        product_ids |= prod_ids

    recompute_location_counters(touched, product_ids=product_ids)

    order = co_items[0].order if co_items else None
    for item in items_by_product.values():
        set_reserved_quantity(
            item.product_id,
            _co_item_desired(item),
            client_id=getattr(order, "client_id", None),
            customer_order_item=item,
        )


# --------------------------------------------------------------------------- #
# customer orders
# --------------------------------------------------------------------------- #


def _co_item_desired(item) -> int:
    return max(0, int(item.quantity or 0) - int(item.delivered_quantity or 0))


@transaction.atomic
def sync_co_item_reservations(order, items: Iterable | None = None) -> None:
    """Align holds for a customer order's items with the order status.

    Holding statuses reserve ``quantity - delivered_quantity`` per item;
    ``delivered``/``billed``/``paid`` fulfil; ``cancelled`` releases.
    """
    if items is None:
        items = list(order.items.all())
    status = str(order.status)
    for item in items:
        if not item.product_id:
            continue
        if status in CO_RELEASE_STATUSES:
            release(customer_order_item=item, note=f"CO {order.pk} cancelled")
        elif status in CO_FULFILL_STATUSES:
            fulfill(customer_order_item=item, note=f"CO {order.pk} {status}")
        else:
            set_reserved_quantity(
                item.product_id,
                _co_item_desired(item),
                client_id=order.client_id,
                customer_order_item=item,
            )


@transaction.atomic
def on_co_status_change(order, old_status: str | None) -> None:
    """Hook for ``client.Order`` status transitions."""
    status = str(order.status)
    if status == (old_status or ""):
        return
    if status in CO_RELEASE_STATUSES or status in CO_FULFILL_STATUSES:
        sync_co_item_reservations(order)
    elif (old_status or "") in (CO_RELEASE_STATUSES | CO_FULFILL_STATUSES):
        # Re-opened order: re-establish holds.
        sync_co_item_reservations(order)


# --------------------------------------------------------------------------- #
# purchase orders (incoming)
# --------------------------------------------------------------------------- #


def _po_item_client_id(item) -> int | None:
    if item.client_id:
        return item.client_id
    order = item.order
    sale_order_id = getattr(order, "sale_order_id", None)
    if sale_order_id and order.sale_order and order.sale_order.client_id:
        return order.sale_order.client_id
    co_item = getattr(item, "client_order_item", None)
    if co_item is not None and co_item.order_id and co_item.order.client_id:
        return co_item.order.client_id
    return None


def _incoming_target_location(item) -> InventoryLocation:
    """Location an open PO line is expected to land at.

    Prefers an existing location for (product, client), then a shared one,
    otherwise creates an empty row at the default "Unassigned" location.
    """
    client_id = _po_item_client_id(item)
    candidates = _locked_locations(item.product_id, client_id)
    if client_id is not None:
        for loc in candidates:
            if loc.client_id == client_id:
                return loc
    for loc in candidates:
        if loc.client_id is None:
            return loc
    if candidates:
        return candidates[0]
    default_location = Location.get_default_location()
    location, _ = InventoryLocation.objects.get_or_create(
        product_id=item.product_id,
        location=default_location,
        client_id=client_id,
        defaults={"quantity": 0},
    )
    return location


def _po_item_desired_incoming(item) -> int:
    order = item.order
    if str(order.status) in PO_CANCELED_STATUSES:
        return 0
    return max(0, int(item.quantity or 0) - int(item.received_quantity or 0))


def _rejected_incoming_quantity(item) -> int:
    total = (
        InventoryReservation.objects.filter(
            purchase_order_item_id=item.pk,
            kind=ReservationKindChoices.INCOMING,
            status=ReservationStatusChoices.REJECTED,
        ).aggregate(total=Sum("quantity"))["total"]
    )
    return int(total or 0)


def _lock_incoming_reservation(reservation) -> InventoryReservation:
    pk = reservation if isinstance(reservation, int) else reservation.pk
    row = (
        InventoryReservation.objects.select_for_update(of=("self",))
        .select_related(
            "inventory_location__location",
            "product",
            "purchase_order_item__order",
        )
        .get(pk=pk)
    )
    if row.kind != ReservationKindChoices.INCOMING:
        raise ValueError("Only incoming reservations can be accepted or rejected")
    if row.status != ReservationStatusChoices.ACTIVE:
        raise ValueError("Only active incoming reservations can be accepted or rejected")
    if not row.purchase_order_item_id:
        raise ValueError("Incoming reservation is missing a purchase order item")
    return row


@transaction.atomic
def accept_incoming(
    reservation, quantity: int | None = None
) -> InventoryReservation:
    """Add incoming units to on-hand and mark them received on the PO line.

    ``quantity`` defaults to the remaining reservation quantity. The PO line's
    ``received_quantity`` is advanced and incoming rows are re-synced.
    """
    from inventory.services.locations import add_on_hand
    from purchase_order.constants import OrderStatusChoices
    from purchase_order.models import OrderItem

    row = _lock_incoming_reservation(reservation)
    remaining = int(row.quantity or 0)
    qty = remaining if quantity is None else int(quantity)
    if qty < 1:
        raise ValueError("quantity must be at least 1")
    if qty > remaining:
        raise ValueError(f"quantity {qty} exceeds remaining incoming {remaining}")

    po_item = row.purchase_order_item
    ordered = int(po_item.quantity or 0)
    already_received = int(po_item.received_quantity or 0)
    open_qty = max(0, ordered - already_received)
    if open_qty <= 0:
        raise ValueError("Purchase order item is already fully received")
    qty = min(qty, open_qty)

    add_on_hand(row.product, row.inventory_location.location, qty)
    OrderItem.objects.filter(pk=po_item.pk).update(
        received_quantity=already_received + qty,
        updated_at=timezone.now(),
    )
    po_item.refresh_from_db()
    sync_incoming_for_po_items([po_item])

    purchase_order = po_item.order
    still_open = OrderItem.objects.filter(
        order=purchase_order, received_quantity__lt=F("quantity")
    ).exists()
    if not still_open:
        purchase_order.status = OrderStatusChoices.PROCESSED
        purchase_order.save(update_fields=["status"])

    row.refresh_from_db()
    return row


@transaction.atomic
def reject_incoming(reservation) -> InventoryReservation:
    """Deactivate an incoming row without adding on-hand."""
    row = _lock_incoming_reservation(reservation)
    loc_ids, product_ids = _close_rows(
        [row],
        ReservationStatusChoices.REJECTED,
        f"PO item {row.purchase_order_item_id} incoming rejected",
    )
    recompute_location_counters(loc_ids, product_ids=product_ids)
    row.refresh_from_db()
    return row


@transaction.atomic
def sync_incoming_for_po_items(items: Iterable) -> None:
    """Align ``incoming`` rows with ``quantity - received_quantity`` per PO line.

    Fully received lines are marked ``fulfilled``; canceled POs are ``released``.
    Rejected incoming is left closed; only quantity beyond the rejected total
    is recreated (e.g. a later PO quantity increase).
    """
    for item in items:
        if not item.product_id:
            continue
        desired = _po_item_desired_incoming(item)
        rows = _active_rows(
            ReservationKindChoices.INCOMING,
            item.product_id,
            purchase_order_item_id=item.pk,
        )
        current = sum(int(row.quantity or 0) for row in rows)
        touched: set[int] = {row.inventory_location_id for row in rows}

        if desired == current and (rows or desired == 0):
            continue

        if desired == 0:
            canceled = str(item.order.status) in PO_CANCELED_STATUSES
            status = (
                ReservationStatusChoices.RELEASED
                if canceled
                else ReservationStatusChoices.FULFILLED
            )
            note = (
                f"PO {item.order_id} canceled" if canceled else f"PO item {item.pk} received"
            )
            loc_ids, _ = _close_rows(rows, status, note)
            touched |= loc_ids
        elif rows:
            delta = desired - current
            if delta > 0:
                rows[0].quantity += delta
                rows[0].save(update_fields=["quantity", "updated_at"])
            else:
                excess = -delta
                for row in sorted(rows, key=lambda r: r.pk, reverse=True):
                    if excess <= 0:
                        break
                    take = min(excess, int(row.quantity or 0))
                    row.quantity -= take
                    excess -= take
                    if row.quantity <= 0:
                        row.delete()
                    else:
                        row.save(update_fields=["quantity", "updated_at"])
        else:
            extra = desired - _rejected_incoming_quantity(item)
            if extra <= 0:
                continue
            location = _incoming_target_location(item)
            InventoryReservation.objects.create(
                inventory_location=location,
                product_id=item.product_id,
                kind=ReservationKindChoices.INCOMING,
                quantity=extra,
                purchase_order_item=item,
                note=f"PO {getattr(item.order, 'po_number', item.order_id)}",
            )
            touched.add(location.pk)

        recompute_location_counters(touched, product_ids=[item.product_id])


@transaction.atomic
def release_incoming_for_po(order) -> int:
    """Release all incoming rows for a (canceled) purchase order."""
    rows = list(
        InventoryReservation.objects.select_for_update().filter(
            kind=ReservationKindChoices.INCOMING,
            status=ReservationStatusChoices.ACTIVE,
            purchase_order_item__order_id=order.pk,
        )
    )
    location_ids, product_ids = _close_rows(
        rows, ReservationStatusChoices.RELEASED, f"PO {order.pk} canceled"
    )
    recompute_location_counters(location_ids, product_ids=product_ids)
    return len(rows)
