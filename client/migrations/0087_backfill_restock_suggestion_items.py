"""Copy ``RestockSuggestion.legacy_items`` JSON into ``RestockSuggestionItem`` rows.

Forward: one row per JSON entry, ``ordering`` = list index, ``product`` set
only when the referenced Product still exists. Reverse: rebuild the JSON list
from the rows (``quantity_reserved`` from any reservations still pointing at
the item; ``inventory.0032`` reverses before this runs, so it is usually 0).
"""

from decimal import Decimal, InvalidOperation

from django.db import migrations

VALID_REJECT_REASONS = {"out_of_stock", "client_rejected", "overstock"}


def _as_int(value, default=0) -> int:
    if value in (None, ""):
        return default
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        try:
            return max(0, int(float(value)))
        except (TypeError, ValueError):
            return default


def _as_decimal(value) -> Decimal:
    if value in (None, ""):
        return Decimal("0")
    try:
        return Decimal(str(value)).quantize(Decimal("0.01"))
    except (InvalidOperation, TypeError, ValueError):
        return Decimal("0")


def _as_dict(entry) -> dict:
    if isinstance(entry, dict):
        return entry
    if hasattr(entry, "model_dump"):
        return entry.model_dump()
    return dict(entry)


def forwards(apps, schema_editor):
    RestockSuggestion = apps.get_model("client", "RestockSuggestion")
    RestockSuggestionItem = apps.get_model("client", "RestockSuggestionItem")
    Product = apps.get_model("inventory", "Product")

    existing_products = set(Product.objects.values_list("pk", flat=True))
    rows = []

    for suggestion in RestockSuggestion.objects.only("pk", "legacy_items").iterator(
        chunk_size=500
    ):
        entries = suggestion.legacy_items or []
        for index, raw in enumerate(entries):
            entry = _as_dict(raw)
            product_id = _as_int(entry.get("product_id"), default=0) or None
            if product_id not in existing_products:
                product_id = None
            quantity_suggested = _as_int(entry.get("quantity_suggested"))
            accepted_raw = entry.get("quantity_accepted")
            quantity_accepted = (
                quantity_suggested
                if accepted_raw in (None, "")
                else _as_int(accepted_raw, default=quantity_suggested)
            )
            reject_reason = entry.get("reject_reason") or ""
            if reject_reason not in VALID_REJECT_REASONS:
                reject_reason = ""
            rows.append(
                RestockSuggestionItem(
                    restock_suggestion_id=suggestion.pk,
                    ordering=index,
                    product_id=product_id,
                    toast_product_identifier=str(
                        entry.get("toast_product_identifier") or ""
                    )[:255],
                    product_name=str(entry.get("product_name") or "")[:255],
                    image=(str(entry["image"])[:1024] if entry.get("image") else None),
                    quantity_sold=_as_int(entry.get("quantity_sold")),
                    quantity_suggested=quantity_suggested,
                    quantity_accepted=quantity_accepted,
                    minimum_order_quantity=_as_int(entry.get("minimum_order_quantity")),
                    gross_amount=_as_decimal(entry.get("gross_amount")),
                    is_active=entry.get("is_active") is not False,
                    reject_reason=reject_reason,
                )
            )
        if len(rows) >= 2000:
            RestockSuggestionItem.objects.bulk_create(rows)
            rows = []

    if rows:
        RestockSuggestionItem.objects.bulk_create(rows)


def backwards(apps, schema_editor):
    RestockSuggestion = apps.get_model("client", "RestockSuggestion")
    RestockSuggestionItem = apps.get_model("client", "RestockSuggestionItem")

    reserved_by_item: dict[int, int] = {}
    try:
        InventoryReservation = apps.get_model("inventory", "InventoryReservation")
        if any(
            f.name == "restock_suggestion_item"
            for f in InventoryReservation._meta.get_fields()
        ):
            for row in InventoryReservation.objects.filter(
                restock_suggestion_item__isnull=False,
                kind="reserved",
                status="active",
            ).values_list("restock_suggestion_item_id", "quantity"):
                reserved_by_item[row[0]] = reserved_by_item.get(row[0], 0) + int(
                    row[1]
                )
    except LookupError:
        pass

    grouped: dict[int, list] = {}
    for item in RestockSuggestionItem.objects.order_by(
        "restock_suggestion_id", "ordering", "id"
    ).iterator(chunk_size=1000):
        grouped.setdefault(item.restock_suggestion_id, []).append(
            {
                "toast_product_identifier": item.toast_product_identifier,
                "product_id": item.product_id,
                "product_name": item.product_name,
                "quantity_sold": item.quantity_sold,
                "quantity_suggested": item.quantity_suggested,
                "quantity_accepted": item.quantity_accepted,
                "image": item.image,
                "minimum_order_quantity": item.minimum_order_quantity,
                "quantity_reserved": reserved_by_item.get(item.pk, 0),
                "gross_amount": float(item.gross_amount or 0),
                "is_active": item.is_active,
                "reject_reason": item.reject_reason or None,
            }
        )

    for suggestion in RestockSuggestion.objects.only("pk").iterator(chunk_size=500):
        suggestion.legacy_items = grouped.get(suggestion.pk, [])
        suggestion.save(update_fields=["legacy_items"])

    RestockSuggestionItem.objects.all().delete()


class Migration(migrations.Migration):
    dependencies = [
        ("client", "0086_restocksuggestionitem"),
        ("inventory", "0031_backfill_inventory_reservations"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
