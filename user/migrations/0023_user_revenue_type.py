from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("user", "0022_alter_user_role"),
    ]

    operations = [
        migrations.AddField(
            model_name="user",
            name="revenue_type",
            field=models.CharField(
                choices=[
                    ("cash", "Cash"),
                    ("pro_bono", "Pro Bono"),
                    ("barter", "Barter"),
                ],
                default="cash",
                help_text=(
                    "How invoice value is classified in profitability reports: "
                    "cash, pro bono, or barter."
                ),
                max_length=20,
            ),
        ),
    ]
