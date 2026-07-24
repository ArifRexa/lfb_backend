import app.utils.fields
import django.db.models.expressions
import django.db.models.functions.comparison
from decimal import Decimal
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('billing', '0063_invoicecoline_order'),
    ]

    operations = [
        migrations.RemoveField(
            model_name='bill',
            name='total_amount',
        ),
        migrations.RemoveField(
            model_name='payablebill',
            name='total_amount',
        ),
        migrations.RemoveField(
            model_name='bill',
            name='discount_total',
        ),
        migrations.RemoveField(
            model_name='bill',
            name='tax_total',
        ),
        migrations.RemoveField(
            model_name='invoiceadditionalfeeline',
            name='amount',
        ),
        migrations.RemoveField(
            model_name='invoicecoline',
            name='amount',
        ),
        migrations.RemoveField(
            model_name='invoicecoline',
            name='markup_amount',
        ),
        migrations.RemoveField(
            model_name='invoicepoline',
            name='amount',
        ),
        migrations.RemoveField(
            model_name='invoicepoline',
            name='markup_amount',
        ),
        migrations.RemoveField(
            model_name='invoiceproductlineitem',
            name='amount',
        ),
        migrations.RemoveField(
            model_name='invoicetaskline',
            name='amount',
        ),
        migrations.RemoveField(
            model_name='invoicevendorserviceline',
            name='amount',
        ),
        migrations.RemoveField(
            model_name='projecttimetrackerline',
            name='amount',
        ),
        migrations.AlterField(
            model_name='bill',
            name='discount_value',
            field=models.DecimalField(decimal_places=3, default=Decimal('0.00'), help_text='Discount value (percentage if discount_type is percentage, fixed amount if discount_type is amount)', max_digits=10),
        ),
        migrations.AlterField(
            model_name='bill',
            name='subtotal',
            field=app.utils.fields.MoneyField(decimal_places=3, default=Decimal('0.00'), help_text='Subtotal before tax and discount (calculated on frontend and stored here for reference)', max_digits=16),
        ),
        migrations.AlterField(
            model_name='bill',
            name='tax_value',
            field=models.DecimalField(decimal_places=3, default=Decimal('0.00'), help_text='Tax value (percentage if tax_type is percentage, fixed amount if tax_type is amount)', max_digits=10),
        ),
        migrations.AlterField(
            model_name='bill',
            name='taxable_amount',
            field=app.utils.fields.MoneyField(decimal_places=3, default=Decimal('0.00'), help_text='Total amount of taxable items (used for tax calculation)', max_digits=16),
        ),
        migrations.AlterField(
            model_name='invoiceadditionalfeeline',
            name='unit_price',
            field=app.utils.fields.MoneyField(decimal_places=3, max_digits=16),
        ),
        migrations.AlterField(
            model_name='invoicecoline',
            name='cost_tax',
            field=app.utils.fields.MoneyField(decimal_places=3, default=Decimal('0'), max_digits=16),
        ),
        migrations.AlterField(
            model_name='invoicecoline',
            name='unit_cost',
            field=app.utils.fields.MoneyField(decimal_places=3, default=Decimal('0'), max_digits=16),
        ),
        migrations.AlterField(
            model_name='invoicecoline',
            name='unit_price',
            field=app.utils.fields.MoneyField(decimal_places=3, default=Decimal('0'), max_digits=16),
        ),
        migrations.AlterField(
            model_name='invoicepayment',
            name='amount',
            field=app.utils.fields.MoneyField(decimal_places=3, help_text='Amount of the payment', max_digits=16),
        ),
        migrations.AlterField(
            model_name='invoicepoline',
            name='cost_tax',
            field=app.utils.fields.MoneyField(decimal_places=3, default=Decimal('0'), max_digits=16),
        ),
        migrations.AlterField(
            model_name='invoicepoline',
            name='unit_cost',
            field=app.utils.fields.MoneyField(decimal_places=3, default=Decimal('0'), max_digits=16),
        ),
        migrations.AlterField(
            model_name='invoicepoline',
            name='unit_price',
            field=app.utils.fields.MoneyField(decimal_places=3, default=Decimal('0'), max_digits=16),
        ),
        migrations.AlterField(
            model_name='invoiceproductlineitem',
            name='unit_cost',
            field=app.utils.fields.MoneyField(decimal_places=3, default=Decimal('0'), max_digits=16),
        ),
        migrations.AlterField(
            model_name='invoiceproductlineitem',
            name='unit_price',
            field=app.utils.fields.MoneyField(decimal_places=3, default=Decimal('0'), max_digits=16),
        ),
        migrations.AlterField(
            model_name='invoiceshipmentline',
            name='amount',
            field=app.utils.fields.MoneyField(decimal_places=3, default=Decimal('0'), max_digits=16),
        ),
        migrations.AlterField(
            model_name='invoicetaskline',
            name='hourly_rate',
            field=app.utils.fields.MoneyField(decimal_places=3, default=Decimal('0'), max_digits=16),
        ),
        migrations.AlterField(
            model_name='invoicevendorserviceline',
            name='rate',
            field=app.utils.fields.MoneyField(decimal_places=3, max_digits=16),
        ),
        migrations.AlterField(
            model_name='payablebill',
            name='discount_total',
            field=app.utils.fields.MoneyField(decimal_places=3, default=Decimal('0'), help_text='Calculated discount amount', max_digits=16),
        ),
        migrations.AlterField(
            model_name='payablebill',
            name='discount_value',
            field=models.DecimalField(decimal_places=3, default=Decimal('0'), help_text='Discount value (percentage if discount_type is percentage, fixed amount if discount_type is amount)', max_digits=10),
        ),
        migrations.AlterField(
            model_name='payablebill',
            name='subtotal',
            field=app.utils.fields.MoneyField(decimal_places=3, default=Decimal('0'), help_text='Subtotal before tax and markup', max_digits=16),
        ),
        migrations.AlterField(
            model_name='payablebill',
            name='tax_total',
            field=app.utils.fields.MoneyField(decimal_places=3, default=Decimal('0'), help_text='Calculated tax amount', max_digits=16),
        ),
        migrations.AlterField(
            model_name='payablebill',
            name='tax_value',
            field=models.DecimalField(decimal_places=3, default=Decimal('0'), help_text='Tax value (percentage if tax_type is percentage, fixed amount if tax_type is amount)', max_digits=10),
        ),
        migrations.AlterField(
            model_name='projecttimetrackerline',
            name='hourly_rate',
            field=app.utils.fields.MoneyField(decimal_places=3, default=Decimal('0'), max_digits=16),
        ),
        migrations.AddField(
            model_name='bill',
            name='discount_total',
            field=models.GeneratedField(db_persist=True, expression=models.Case(models.When(discount_type='percentage', then=django.db.models.expressions.CombinedExpression(django.db.models.expressions.CombinedExpression(models.F('subtotal'), '*', models.F('discount_value')), '/', models.Value(100))), models.When(discount_type='amount', then=models.F('discount_value')), default=models.Value(Decimal('0.00')), output_field=app.utils.fields.MoneyField(decimal_places=3, max_digits=16)), output_field=app.utils.fields.MoneyField(decimal_places=3, max_digits=16)),
        ),
        migrations.AddField(
            model_name='bill',
            name='tax_total',
            field=models.GeneratedField(db_persist=True, expression=models.Case(models.When(tax_type='percentage', then=django.db.models.expressions.CombinedExpression(django.db.models.expressions.CombinedExpression(models.F('taxable_amount'), '*', models.F('tax_value')), '/', models.Value(100))), models.When(tax_type='amount', then=models.F('tax_value')), default=models.Value(Decimal('0.00')), output_field=app.utils.fields.MoneyField(decimal_places=3, max_digits=16)), help_text='Total tax amount', output_field=app.utils.fields.MoneyField(decimal_places=3, max_digits=16)),
        ),
        migrations.AddField(
            model_name='invoiceadditionalfeeline',
            name='amount',
            field=models.GeneratedField(db_persist=True, expression=models.ExpressionWrapper(django.db.models.expressions.CombinedExpression(models.F('unit_price'), '*', models.F('quantity')), output_field=app.utils.fields.MoneyField(decimal_places=3, max_digits=16)), output_field=app.utils.fields.MoneyField(decimal_places=3, max_digits=16)),
        ),
        migrations.AddField(
            model_name='invoicecoline',
            name='amount',
            field=models.GeneratedField(db_persist=True, expression=models.ExpressionWrapper(django.db.models.expressions.CombinedExpression(models.F('unit_price'), '*', models.F('quantity')), output_field=app.utils.fields.MoneyField(decimal_places=3, max_digits=16)), output_field=app.utils.fields.MoneyField(decimal_places=3, max_digits=16)),
        ),
        migrations.AddField(
            model_name='invoicecoline',
            name='markup_amount',
            field=models.GeneratedField(db_persist=True, expression=models.Case(models.When(markup_type='percentage', then=django.db.models.expressions.CombinedExpression(django.db.models.expressions.CombinedExpression(django.db.models.expressions.CombinedExpression(models.F('unit_cost'), '*', django.db.models.functions.comparison.Cast(models.F('quantity'), models.DecimalField(decimal_places=3, max_digits=16))), '*', models.F('markup')), '/', models.Value(100))), models.When(markup_type='amount', then=django.db.models.expressions.CombinedExpression(models.F('markup'), '*', django.db.models.functions.comparison.Cast(models.F('quantity'), models.DecimalField(decimal_places=3, max_digits=16)))), default=models.Value(Decimal('0.00')), output_field=app.utils.fields.MoneyField(decimal_places=3, max_digits=16)), output_field=app.utils.fields.MoneyField(decimal_places=3, max_digits=16)),
        ),
        migrations.AddField(
            model_name='invoicepoline',
            name='amount',
            field=models.GeneratedField(db_persist=True, expression=models.ExpressionWrapper(django.db.models.expressions.CombinedExpression(models.F('unit_price'), '*', models.F('quantity')), output_field=app.utils.fields.MoneyField(decimal_places=3, max_digits=16)), output_field=app.utils.fields.MoneyField(decimal_places=3, max_digits=16)),
        ),
        migrations.AddField(
            model_name='invoicepoline',
            name='markup_amount',
            field=models.GeneratedField(db_persist=True, expression=models.Case(models.When(markup_type='percentage', then=django.db.models.expressions.CombinedExpression(django.db.models.expressions.CombinedExpression(django.db.models.expressions.CombinedExpression(models.F('unit_cost'), '*', django.db.models.functions.comparison.Cast(models.F('quantity'), models.DecimalField(decimal_places=3, max_digits=16))), '*', models.F('markup')), '/', models.Value(100))), models.When(markup_type='amount', then=django.db.models.expressions.CombinedExpression(models.F('markup'), '*', django.db.models.functions.comparison.Cast(models.F('quantity'), models.DecimalField(decimal_places=3, max_digits=16)))), default=models.Value(Decimal('0.00')), output_field=app.utils.fields.MoneyField(decimal_places=3, max_digits=16)), output_field=app.utils.fields.MoneyField(decimal_places=3, max_digits=16)),
        ),
        migrations.AddField(
            model_name='invoiceproductlineitem',
            name='amount',
            field=models.GeneratedField(db_persist=True, expression=models.ExpressionWrapper(django.db.models.expressions.CombinedExpression(models.F('unit_price'), '*', models.F('quantity')), output_field=app.utils.fields.MoneyField(decimal_places=3, max_digits=16)), output_field=app.utils.fields.MoneyField(decimal_places=3, max_digits=16)),
        ),
        migrations.AddField(
            model_name='invoicetaskline',
            name='amount',
            field=models.GeneratedField(db_persist=True, expression=models.ExpressionWrapper(django.db.models.expressions.CombinedExpression(models.F('elapsed_hour'), '*', models.F('hourly_rate')), output_field=app.utils.fields.MoneyField(decimal_places=3, max_digits=16)), output_field=app.utils.fields.MoneyField(decimal_places=3, max_digits=16)),
        ),
        migrations.AddField(
            model_name='invoicevendorserviceline',
            name='amount',
            field=models.GeneratedField(db_persist=True, expression=models.ExpressionWrapper(django.db.models.expressions.CombinedExpression(models.F('rate'), '*', models.F('quantity')), output_field=app.utils.fields.MoneyField(decimal_places=3, max_digits=16)), output_field=app.utils.fields.MoneyField(decimal_places=3, max_digits=16)),
        ),
        migrations.AddField(
            model_name='projecttimetrackerline',
            name='amount',
            field=models.GeneratedField(db_persist=True, expression=models.ExpressionWrapper(django.db.models.expressions.CombinedExpression(models.F('elapsed_hour'), '*', models.F('hourly_rate')), output_field=app.utils.fields.MoneyField(decimal_places=3, max_digits=16)), output_field=app.utils.fields.MoneyField(decimal_places=3, max_digits=16)),
        ),
        migrations.AddField(
            model_name='bill',
            name='total_amount',
            field=models.GeneratedField(db_persist=True, expression=django.db.models.expressions.CombinedExpression(django.db.models.expressions.CombinedExpression(models.F('subtotal'), '+', models.Case(models.When(tax_type='percentage', then=django.db.models.expressions.CombinedExpression(django.db.models.expressions.CombinedExpression(models.F('taxable_amount'), '*', models.F('tax_value')), '/', models.Value(100))), models.When(tax_type='amount', then=models.F('tax_value')), default=models.Value(Decimal('0.00')), output_field=app.utils.fields.MoneyField(decimal_places=3, max_digits=16))), '-', models.Case(models.When(discount_type='percentage', then=django.db.models.expressions.CombinedExpression(django.db.models.expressions.CombinedExpression(models.F('subtotal'), '*', models.F('discount_value')), '/', models.Value(100))), models.When(discount_type='amount', then=models.F('discount_value')), default=models.Value(Decimal('0.00')), output_field=app.utils.fields.MoneyField(decimal_places=3, max_digits=16))), help_text='Total amount after tax and discount', output_field=app.utils.fields.MoneyField(decimal_places=3, max_digits=16)),
        ),
        migrations.AddField(
            model_name='payablebill',
            name='total_amount',
            field=models.GeneratedField(db_persist=True, expression=django.db.models.expressions.CombinedExpression(django.db.models.expressions.CombinedExpression(models.F('subtotal'), '+', models.F('tax_total')), '-', models.F('discount_total')), output_field=app.utils.fields.MoneyField(decimal_places=3, max_digits=16)),
        ),
    ]
