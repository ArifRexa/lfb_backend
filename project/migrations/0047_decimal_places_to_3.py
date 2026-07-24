import django.db.models.expressions
from decimal import Decimal
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('project', '0046_project_revenue_type'),
    ]

    operations = [
        migrations.RemoveField(
            model_name='projectadditionalfee',
            name='amount',
        ),
        migrations.AlterField(
            model_name='opportunity',
            name='estimated_budget',
            field=models.DecimalField(blank=True, decimal_places=3, max_digits=12, null=True),
        ),
        migrations.AlterField(
            model_name='project',
            name='billing_amount',
            field=models.DecimalField(blank=True, decimal_places=3, help_text='adhoc/proposal amount', max_digits=16, null=True),
        ),
        migrations.AlterField(
            model_name='project',
            name='hourly_rate',
            field=models.DecimalField(decimal_places=3, default=Decimal('0'), max_digits=16),
        ),
        migrations.AlterField(
            model_name='projectadditionalfee',
            name='unit_price',
            field=models.DecimalField(decimal_places=3, max_digits=16),
        ),
        migrations.AlterField(
            model_name='projectproposal',
            name='est_price',
            field=models.DecimalField(decimal_places=3, default=Decimal('0'), help_text='Estimated price for the project', max_digits=16),
        ),
        migrations.AlterField(
            model_name='proposalversion',
            name='est_price',
            field=models.DecimalField(blank=True, decimal_places=3, help_text='Estimated price for this version of the proposal', max_digits=12, null=True),
        ),
        migrations.AlterField(
            model_name='proposalversion',
            name='hourly_rate',
            field=models.DecimalField(blank=True, decimal_places=3, help_text='Hourly rate for out-of-scope work', max_digits=8, null=True),
        ),
        migrations.AddField(
            model_name='projectadditionalfee',
            name='amount',
            field=models.GeneratedField(db_persist=True, expression=django.db.models.expressions.CombinedExpression(models.F('quantity'), '*', models.F('unit_price')), output_field=models.DecimalField(decimal_places=3, max_digits=16)),
        ),
    ]
