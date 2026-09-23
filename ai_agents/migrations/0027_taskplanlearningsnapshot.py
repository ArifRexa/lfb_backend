# Generated manually for Throttle A12

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("ai_agents", "0026_workflowdraft_soft_thumbs_up"),
    ]

    operations = [
        migrations.CreateModel(
            name="TaskPlanLearningSnapshot",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("is_active", models.BooleanField(default=True)),
                (
                    "project_type",
                    models.CharField(db_index=True, max_length=50, unique=True),
                ),
                ("feedback_count", models.PositiveIntegerField(default=0)),
                ("actions", models.JSONField(blank=True, default=dict)),
                ("sample_reasons", models.JSONField(blank=True, default=list)),
                ("aggregated_at", models.DateTimeField()),
            ],
            options={
                "verbose_name": "Task Plan Learning Snapshot",
                "verbose_name_plural": "Task Plan Learning Snapshots",
                "ordering": ["project_type"],
            },
        ),
    ]
