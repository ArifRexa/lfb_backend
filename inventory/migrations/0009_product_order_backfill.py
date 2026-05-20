from django.db import migrations, models


BATCH_SIZE = 1000


def _compact_order_values(model, db_alias):
    queryset = (
        model._base_manager.using(db_alias)
        .alias(
            _zero_order_last=models.Case(
                models.When(order=0, then=models.Value(1)),
                default=models.Value(0),
                output_field=models.IntegerField(),
            )
        )
        .order_by("_zero_order_last", "order", "id")
    )

    batch = []
    for index, instance in enumerate(queryset.iterator(chunk_size=BATCH_SIZE), start=1):
        if instance.order != index:
            instance.order = index
            batch.append(instance)

        if len(batch) >= BATCH_SIZE:
            model._base_manager.using(db_alias).bulk_update(
                batch, ["order"], batch_size=BATCH_SIZE
            )
            batch.clear()

    if batch:
        model._base_manager.using(db_alias).bulk_update(
            batch, ["order"], batch_size=BATCH_SIZE
        )


def backfill_product_order(apps, schema_editor):
    Product = apps.get_model("inventory", "Product")
    db_alias = schema_editor.connection.alias
    _compact_order_values(Product, db_alias)


class Migration(migrations.Migration):

    dependencies = [
        ('inventory', '0008_alter_product_options'),
    ]

    operations = [
        migrations.AlterField(
            model_name='product',
            name='order',
            field=models.PositiveIntegerField(default=0, db_index=True, help_text='Display order for variants under a parent product.'),
        ),
        migrations.RunPython(
            backfill_product_order,
            reverse_code=migrations.RunPython.noop,
        ),
    ]