from django.contrib.postgres.operations import TrigramExtension
from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("project", "0015_project_billing_amount_project_billing_type"),
    ]

    operations = [
        TrigramExtension(),
    ]
