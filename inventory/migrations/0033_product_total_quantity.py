"""Add cached ``Product.total_quantity`` and backfill from location on-hand."""

from django.db import migrations, models
from django.db.models import IntegerField, OuterRef, Subquery, Sum, Value
from django.db.models.functions import Coalesce


def backfill_total_quantity(apps, schema_editor):
    Product = apps.get_model("inventory", "Product")
    InventoryLocation = apps.get_model("inventory", "InventoryLocation")
    on_hand = (
        InventoryLocation.objects.filter(product_id=OuterRef("pk"))
        .values("product_id")
        .annotate(total=Sum("quantity"))
        .values("total")[:1]
    )
    Product.objects.update(
        total_quantity=Coalesce(
            Subquery(on_hand, output_field=IntegerField()),
            Value(0),
        )
    )


def noop_reverse(apps, schema_editor):
    pass


class Migration(migrations.Migration):
    dependencies = [
        ("inventory", "0032_reservation_restock_suggestion_item"),
    ]

    operations = [
        migrations.AddField(
            model_name="product",
            name="total_quantity",
            field=models.PositiveIntegerField(
                default=0,
                editable=False,
                help_text=(
                    "On-hand units across this product's inventory locations. "
                    "Maintained by inventory.services.reservation."
                ),
            ),
        ),
        migrations.RunPython(backfill_total_quantity, noop_reverse),
    ]
