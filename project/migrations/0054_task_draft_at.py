from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("project", "0053_alter_task_dependent_status_alter_task_status_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="task",
            name="draft_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
