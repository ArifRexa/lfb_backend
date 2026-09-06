"""Point restock holds at ``client.RestockSuggestionItem`` instead of the suggestion.

Forward: every reservation row with ``restock_suggestion_id`` is re-pointed at
the suggestion's item with the same product (split across multiple same-product
lines by ``ordering``; rows with no matching line are released). Reverse maps
rows back to the parent suggestion.
"""

from collections import defaultdict

import django.db.models.deletion
from django.db import migrations, models
from django.db.models import Q, Sum
from django.utils import timezone

RESERVED = "reserved"
INCOMING = "incoming"
ACTIVE = "active"
RELEASED = "released"


def _flush_deferred_constraints(schema_editor):
    """Fire deferred FK checks so a later ALTER TABLE in this transaction can proceed."""
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute("SET CONSTRAINTS ALL IMMEDIATE")


def _recompute(apps, location_ids, product_ids):
    InventoryLocation = apps.get_model("inventory", "InventoryLocation")
    InventoryReservation = apps.get_model("inventory", "InventoryReservation")
    Product = apps.get_model("inventory", "Product")

    location_ids = {pk for pk in location_ids if pk}
    product_ids = {pk for pk in product_ids if pk}
    if location_ids:
        sums = defaultdict(lambda: defaultdict(int))
        for row in (
            InventoryReservation.objects.filter(
                inventory_location_id__in=location_ids, status=ACTIVE
            )
            .values("inventory_location_id", "kind")
            .annotate(total=Sum("quantity"))
        ):
            sums[row["inventory_location_id"]][row["kind"]] = int(row["total"] or 0)
        for loc in InventoryLocation.objects.filter(pk__in=location_ids):
            InventoryLocation.objects.filter(pk=loc.pk).update(
                quantity_reserved=sums[loc.pk][RESERVED],
                quantity_incoming=sums[loc.pk][INCOMING],
            )
            product_ids.add(loc.product_id)
    for product_id in product_ids:
        total = InventoryLocation.objects.filter(product_id=product_id).aggregate(
            t=Sum("quantity_reserved")
        )["t"]
        Product.objects.filter(pk=product_id).update(reserved_quantity=int(total or 0))


def forwards(apps, schema_editor):
    InventoryReservation = apps.get_model("inventory", "InventoryReservation")
    RestockSuggestionItem = apps.get_model("client", "RestockSuggestionItem")

    rows = list(
        InventoryReservation.objects.filter(restock_suggestion__isnull=False).order_by(
            "restock_suggestion_id", "product_id", "id"
        )
    )
    if not rows:
        _flush_deferred_constraints(schema_editor)
        return

    suggestion_ids = {r.restock_suggestion_id for r in rows}
    # (suggestion_id, product_id) -> [items ordered by ordering]
    lines: dict[tuple[int, int], list] = defaultdict(list)
    for item in RestockSuggestionItem.objects.filter(
        restock_suggestion_id__in=suggestion_ids, product__isnull=False
    ).order_by("restock_suggestion_id", "ordering", "id"):
        lines[(item.restock_suggestion_id, item.product_id)].append(item)

    # Remaining capacity per item while splitting active rows across lines.
    capacity: dict[int, int] = {}
    for items in lines.values():
        for item in items:
            capacity[item.pk] = (
                int(item.quantity_accepted or 0) if item.is_active else 0
            )

    now = timezone.now()
    touched_locations: set[int] = set()
    touched_products: set[int] = set()
    new_rows = []

    for row in rows:
        candidates = lines.get((row.restock_suggestion_id, row.product_id), [])
        if not candidates:
            if row.status == ACTIVE:
                row.status = RELEASED
                row.released_at = now
                row.note = "Released: no matching restock line during migration"[:512]
                touched_locations.add(row.inventory_location_id)
                touched_products.add(row.product_id)
            row.restock_suggestion_id = None
            row.save()
            continue

        if len(candidates) == 1 or row.status != ACTIVE:
            row.restock_suggestion_item_id = candidates[0].pk
            row.restock_suggestion_id = None
            if row.status == ACTIVE:
                capacity[candidates[0].pk] -= int(row.quantity or 0)
            row.save()
            continue

        # Several lines for the same product: fill in ordering, remainder -> last.
        remaining = int(row.quantity or 0)
        allocation: list[tuple[int, int]] = []
        for item in candidates:
            if remaining <= 0:
                break
            take = min(remaining, max(0, capacity[item.pk]))
            if take > 0:
                allocation.append((item.pk, take))
                capacity[item.pk] -= take
                remaining -= take
        if remaining > 0:
            if allocation and allocation[-1][0] == candidates[-1].pk:
                allocation[-1] = (allocation[-1][0], allocation[-1][1] + remaining)
            else:
                allocation.append((candidates[-1].pk, remaining))

        first_item_id, first_qty = allocation[0]
        row.restock_suggestion_item_id = first_item_id
        row.restock_suggestion_id = None
        row.quantity = first_qty
        row.save()
        for item_id, qty in allocation[1:]:
            new_rows.append(
                InventoryReservation(
                    inventory_location_id=row.inventory_location_id,
                    product_id=row.product_id,
                    kind=row.kind,
                    quantity=qty,
                    status=row.status,
                    note=row.note,
                    restock_suggestion_item_id=item_id,
                    created_at=row.created_at,
                    updated_at=now,
                )
            )

    if new_rows:
        InventoryReservation.objects.bulk_create(new_rows)

    _recompute(apps, touched_locations, touched_products)
    _flush_deferred_constraints(schema_editor)


def backwards(apps, schema_editor):
    InventoryReservation = apps.get_model("inventory", "InventoryReservation")
    RestockSuggestionItem = apps.get_model("client", "RestockSuggestionItem")

    parent_by_item = dict(
        RestockSuggestionItem.objects.values_list("pk", "restock_suggestion_id")
    )
    for row in InventoryReservation.objects.filter(
        restock_suggestion_item__isnull=False
    ):
        row.restock_suggestion_id = parent_by_item.get(row.restock_suggestion_item_id)
        row.restock_suggestion_item_id = None
        if row.restock_suggestion_id is None and row.status == ACTIVE:
            row.status = RELEASED
            row.released_at = timezone.now()
        row.save()
    _flush_deferred_constraints(schema_editor)


class Migration(migrations.Migration):
    dependencies = [
        ("inventory", "0031_backfill_inventory_reservations"),
        ("client", "0087_backfill_restock_suggestion_items"),
    ]

    operations = [
        migrations.AddField(
            model_name="inventoryreservation",
            name="restock_suggestion_item",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="inventory_reservations",
                to="client.restocksuggestionitem",
            ),
        ),
        # Old constraints reference restock_suggestion; drop them before moving.
        migrations.RemoveConstraint(
            model_name="inventoryreservation",
            name="inventoryreservation_exactly_one_source",
        ),
        migrations.RemoveConstraint(
            model_name="inventoryreservation",
            name="inventoryreservation_kind_matches_source",
        ),
        migrations.RunPython(forwards, backwards),
        migrations.RemoveField(
            model_name="inventoryreservation",
            name="restock_suggestion",
        ),
        migrations.AddConstraint(
            model_name="inventoryreservation",
            constraint=models.CheckConstraint(
                condition=(
                    Q(
                        restock_suggestion_item__isnull=False,
                        customer_order_item__isnull=True,
                        purchase_order_item__isnull=True,
                    )
                    | Q(
                        restock_suggestion_item__isnull=True,
                        customer_order_item__isnull=False,
                        purchase_order_item__isnull=True,
                    )
                    | Q(
                        restock_suggestion_item__isnull=True,
                        customer_order_item__isnull=True,
                        purchase_order_item__isnull=False,
                    )
                ),
                name="inventoryreservation_exactly_one_source",
            ),
        ),
        migrations.AddConstraint(
            model_name="inventoryreservation",
            constraint=models.CheckConstraint(
                condition=(
                    Q(kind="incoming", purchase_order_item__isnull=False)
                    | Q(kind="reserved", purchase_order_item__isnull=True)
                ),
                name="inventoryreservation_kind_matches_source",
            ),
        ),
    ]
