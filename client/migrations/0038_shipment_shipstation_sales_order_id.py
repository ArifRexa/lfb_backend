from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("client", "0037_order_po_received_status"),
    ]

    operations = [
        migrations.AddField(
            model_name="shipment",
            name="shipstation_sales_order_id",
            field=models.CharField(
                blank=True,
                default="",
                help_text="ShipStation sales order ID returned when the shipment is created",
                max_length=255,
            ),
        ),
    ]
