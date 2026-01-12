# Generated manually for converting purchase_order ForeignKey to purchase_orders ManyToManyField

from django.db import migrations, models


def migrate_purchase_order_data(apps, schema_editor):
    """
    Migrate existing purchase_order ForeignKey data to purchase_orders ManyToManyField.

    For each Bill that has a purchase_order set, add that PO to the purchase_orders M2M field.
    """
    Bill = apps.get_model('billing', 'Bill')

    # Get all bills that have a purchase_order
    bills_with_po = Bill.objects.exclude(purchase_order__isnull=True)

    for bill in bills_with_po:
        # Add the old purchase_order to the new purchase_orders M2M field
        bill.purchase_orders.add(bill.purchase_order)


def reverse_migrate_purchase_order_data(apps, schema_editor):
    """
    Reverse migration: Copy first purchase_order from M2M back to ForeignKey.

    Note: This will only preserve the first PO if there are multiple.
    """
    Bill = apps.get_model('billing', 'Bill')

    for bill in Bill.objects.prefetch_related('purchase_orders').all():
        pos = bill.purchase_orders.all()
        if pos.exists():
            # Set the first PO as the purchase_order FK
            bill.purchase_order = pos.first()
            bill.save(update_fields=['purchase_order'])


class Migration(migrations.Migration):

    dependencies = [
        ('billing', '0006_remove_billvendorinvoice_line_item_references_and_more'),
        ('purchase_order', '0022_orderitem_amount'),  # Ensure purchase_order app is migrated
    ]

    operations = [
        # Step 1: Add new ManyToManyField (without removing old FK yet)
        migrations.AddField(
            model_name='bill',
            name='purchase_orders',
            field=models.ManyToManyField(
                blank=True,
                help_text='Optional: Purchase orders this bill is for (can be multiple)',
                related_name='bills',
                to='purchase_order.order'
            ),
        ),

        # Step 2: Migrate data from old FK to new M2M
        migrations.RunPython(
            migrate_purchase_order_data,
            reverse_code=reverse_migrate_purchase_order_data
        ),

        # Step 3: Remove old ForeignKey field
        migrations.RemoveField(
            model_name='bill',
            name='purchase_order',
        ),
    ]
