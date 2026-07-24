import django.db.models.expressions
from decimal import Decimal
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('client', '0054_alter_restocksuggestion_date'),
    ]

    operations = [
        migrations.RemoveField(
            model_name='shipment',
            name='amount',
        ),
        migrations.RemoveField(
            model_name='shipmentitem',
            name='amount',
        ),
        migrations.AlterField(
            model_name='orderitem',
            name='unit_cost',
            field=models.DecimalField(blank=True, decimal_places=3, help_text='Cost per unit of the product LFB pays', max_digits=16, null=True),
        ),
        migrations.AlterField(
            model_name='orderitem',
            name='unit_price',
            field=models.DecimalField(blank=True, decimal_places=3, help_text='rate the customer pays per unit', max_digits=16, null=True),
        ),
        migrations.AlterField(
            model_name='shipment',
            name='shipping_amount',
            field=models.DecimalField(decimal_places=3, default=Decimal('0'), max_digits=16),
        ),
        migrations.AlterField(
            model_name='shipment',
            name='subtotal',
            field=models.DecimalField(decimal_places=3, default=Decimal('0'), max_digits=16),
        ),
        migrations.AlterField(
            model_name='shipment',
            name='tax_amount',
            field=models.DecimalField(decimal_places=3, default=Decimal('0'), max_digits=16),
        ),
        migrations.AlterField(
            model_name='shipmentitem',
            name='unit_price',
            field=models.DecimalField(blank=True, decimal_places=3, max_digits=20, null=True),
        ),
        migrations.AddField(
            model_name='shipment',
            name='amount',
            field=models.GeneratedField(db_persist=True, expression=django.db.models.expressions.CombinedExpression(models.F('subtotal'), '+', models.F('tax_amount')), output_field=models.DecimalField(decimal_places=3, max_digits=16)),
        ),
        migrations.AddField(
            model_name='shipmentitem',
            name='amount',
            field=models.GeneratedField(db_persist=True, expression=django.db.models.expressions.CombinedExpression(models.F('unit_price'), '*', models.F('quantity')), output_field=models.DecimalField(decimal_places=3, max_digits=10)),
        ),
    ]
