import django.contrib.postgres.fields
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("client", "0040_shipment_shipstation_data"),
    ]

    operations = [
        migrations.AddField(
            model_name="shipment",
            name="packages",
            field=django.contrib.postgres.fields.ArrayField(
                base_field=models.JSONField(),
                blank=True,
                default=list,
                help_text=(
                    "Shipment packages sent to ShipStation. Each entry supports "
                    "weight.value, weight.unit, and optional dimensions "
                    "(length, width, height, unit)."
                ),
                size=None,
            ),
        ),
    ]
