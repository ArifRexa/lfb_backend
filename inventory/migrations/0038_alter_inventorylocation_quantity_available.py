import django.db.models.expressions
from django.db import migrations, models


class Migration(migrations.Migration):
    # GeneratedFields cannot be altered in place, so the column is dropped and
    # re-added to switch the output field (and drop its `>= 0` check).
    dependencies = [
        ('inventory', '0037_shopifylocation'),
    ]

    operations = [
        migrations.RemoveField(
            model_name='inventorylocation',
            name='quantity_available',
        ),
        migrations.AddField(
            model_name='inventorylocation',
            name='quantity_available',
            field=models.GeneratedField(db_persist=True, expression=django.db.models.expressions.CombinedExpression(models.F('quantity'), '-', models.F('quantity_reserved')), output_field=models.IntegerField()),
        ),
    ]
