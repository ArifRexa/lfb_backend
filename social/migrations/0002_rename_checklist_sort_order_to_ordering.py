from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("social", "0001_clientfeed_generic_foreign_key"),
    ]

    operations = [
        migrations.RenameField(
            model_name="shootchecklistitem",
            old_name="sort_order",
            new_name="ordering",
        ),
    ]
