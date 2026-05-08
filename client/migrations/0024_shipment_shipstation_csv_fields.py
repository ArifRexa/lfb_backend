# Generated manually for ShipStation CSV import support.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("client", "0023_alter_orderitem_product"),
    ]

    operations = [
        migrations.AddField(
            model_name="shipment",
            name="recipient",
            field=models.CharField(
                blank=True,
                default="",
                help_text="Recipient name imported from ShipStation CSV",
                max_length=255,
            ),
        ),
        migrations.AddField(
            model_name="shipment",
            name="service",
            field=models.CharField(
                blank=True,
                default="",
                help_text="Shipment service imported from ShipStation CSV",
                max_length=255,
            ),
        ),
        migrations.AddField(
            model_name="shipment",
            name="zone",
            field=models.CharField(
                blank=True,
                default="",
                help_text="Shipment zone imported from ShipStation CSV",
                max_length=64,
            ),
        ),
    ]
