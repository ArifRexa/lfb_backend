from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("project", "0045_merge_20260717_1909"),
    ]

    operations = [
        migrations.AddField(
            model_name="project",
            name="revenue_type",
            field=models.CharField(
                blank=True,
                choices=[
                    ("cash", "Cash"),
                    ("pro_bono", "Pro Bono"),
                    ("barter", "Barter"),
                ],
                default="",
                help_text=(
                    "Optional project override for the client's profitability "
                    "revenue type."
                ),
                max_length=20,
            ),
        ),
    ]
