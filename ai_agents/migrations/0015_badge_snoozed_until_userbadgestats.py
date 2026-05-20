import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("ai_agents", "0014_bravo_schema_embedding"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        # Gap 2: snooze field on Badge
        migrations.AddField(
            model_name="badge",
            name="snoozed_until",
            field=models.DateTimeField(
                blank=True,
                null=True,
                help_text="Hide this badge from the active queue until this time",
            ),
        ),
        # Gap 3: persisted gamification stats per user
        migrations.CreateModel(
            name="UserBadgeStats",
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
                (
                    "xp_total",
                    models.PositiveIntegerField(
                        default=0,
                        help_text="Lifetime XP earned from resolving badges",
                    ),
                ),
                (
                    "total_resolved",
                    models.PositiveIntegerField(
                        default=0,
                        help_text="Lifetime count of human/bravo-resolved badges",
                    ),
                ),
                (
                    "level",
                    models.PositiveSmallIntegerField(
                        default=1,
                        help_text="Current level (1-20). Increases every 10 resolved badges.",
                    ),
                ),
                (
                    "streak_days",
                    models.PositiveSmallIntegerField(
                        default=0,
                        help_text="Consecutive days the user has resolved at least one badge",
                    ),
                ),
                (
                    "last_resolved_date",
                    models.DateField(
                        blank=True,
                        null=True,
                        help_text="Date of the most recent active resolve (used to compute streak)",
                    ),
                ),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "user",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="badge_stats",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "verbose_name": "User Badge Stats",
                "verbose_name_plural": "User Badge Stats",
            },
        ),
    ]
