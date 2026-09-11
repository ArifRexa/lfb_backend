from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("client", "0087_backfill_restock_suggestion_items"),
        ("inventory", "0032_reservation_restock_suggestion_item"),
    ]

    operations = [
        migrations.RemoveField(
            model_name="historicalrestocksuggestion",
            name="legacy_items",
        ),
        migrations.RemoveField(
            model_name="restocksuggestion",
            name="legacy_items",
        ),
    ]
