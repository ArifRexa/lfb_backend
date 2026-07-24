import django.db.models.expressions
from decimal import Decimal
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('purchase_order', '0044_alter_orderitem_client_order_item'),
    ]

    operations = [
        migrations.RemoveField(
            model_name='orderitem',
            name='amount',
        ),
        migrations.AlterField(
            model_name='order',
            name='shipping_cost',
            field=models.DecimalField(decimal_places=3, default=Decimal('0'), max_digits=16),
        ),
        migrations.AlterField(
            model_name='order',
            name='tax_amount',
            field=models.DecimalField(decimal_places=3, default=Decimal('0'), max_digits=16),
        ),
        migrations.AlterField(
            model_name='orderitem',
            name='unit_cost',
            field=models.DecimalField(blank=True, decimal_places=3, max_digits=20, null=True),
        ),
        migrations.AlterField(
            model_name='ordervendorservice',
            name='amount',
            field=models.DecimalField(decimal_places=3, max_digits=20),
        ),
        migrations.AlterField(
            model_name='ordervendorservice',
            name='rate',
            field=models.DecimalField(decimal_places=3, max_digits=20),
        ),
        migrations.AlterField(
            model_name='receiveshipment',
            name='total_weight',
            field=models.DecimalField(blank=True, decimal_places=3, help_text='The total weight of the shipment in pounds (lbs)', max_digits=10, null=True),
        ),
        migrations.AlterField(
            model_name='vendorservicepricing',
            name='price',
            field=models.DecimalField(decimal_places=3, max_digits=20),
        ),
        migrations.AddField(
            model_name='orderitem',
            name='amount',
            field=models.GeneratedField(db_persist=True, expression=django.db.models.expressions.CombinedExpression(models.F('unit_cost'), '*', models.F('quantity')), output_field=models.DecimalField(decimal_places=3, max_digits=10)),
        ),
    ]
