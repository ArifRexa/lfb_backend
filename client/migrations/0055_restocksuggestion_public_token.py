import uuid

from django.db import migrations, models


def backfill_public_tokens(apps, schema_editor):
    RestockSuggestion = apps.get_model("client", "RestockSuggestion")
    for row in RestockSuggestion.objects.filter(public_token__isnull=True):
        row.public_token = uuid.uuid4()
        row.save(update_fields=["public_token"])


class Migration(migrations.Migration):
    dependencies = [
        ("client", "0054_alter_restocksuggestion_date"),
    ]

    operations = [
        migrations.AddField(
            model_name="restocksuggestion",
            name="public_token",
            field=models.UUIDField(default=uuid.uuid4, editable=False, null=True),
        ),
        migrations.RunPython(backfill_public_tokens, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="restocksuggestion",
            name="public_token",
            field=models.UUIDField(default=uuid.uuid4, editable=False, unique=True),
        ),
    ]
