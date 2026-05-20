import django.contrib.postgres.fields
from django.db import migrations, models

import social.constants


class Migration(migrations.Migration):
    dependencies = [
        ("social", "0002_rename_checklist_sort_order_to_ordering"),
    ]

    operations = [
        migrations.AlterField(
            model_name="concept",
            name="platforms",
            field=django.contrib.postgres.fields.ArrayField(
                base_field=models.CharField(
                    choices=social.constants.PlatformChoices.choices,
                    max_length=24,
                ),
                blank=True,
                default=list,
                size=None,
            ),
        ),
    ]
