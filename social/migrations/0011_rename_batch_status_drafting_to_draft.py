from django.db import migrations, models


def drafting_to_draft(apps, schema_editor):
    ConceptBatch = apps.get_model("social", "ConceptBatch")
    ConceptBatch.objects.filter(status="drafting").update(status="draft")


def draft_to_drafting(apps, schema_editor):
    ConceptBatch = apps.get_model("social", "ConceptBatch")
    ConceptBatch.objects.filter(status="draft").update(status="drafting")


class Migration(migrations.Migration):

    dependencies = [
        ("social", "0010_shoot_client"),
    ]

    operations = [
        migrations.RunPython(drafting_to_draft, draft_to_drafting),
        migrations.AlterField(
            model_name="conceptbatch",
            name="status",
            field=models.CharField(
                choices=[
                    ("draft", "Draft"),
                    ("sent", "Sent to client"),
                    ("client_reviewing", "Client reviewing"),
                    ("finalized", "Finalized"),
                    (
                        "revision_requested",
                        "Revision requested (Toyota tier)",
                    ),
                ],
                default="draft",
                max_length=24,
            ),
        ),
    ]
