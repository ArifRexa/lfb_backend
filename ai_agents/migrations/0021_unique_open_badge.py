from django.db import migrations, models
from django.db.models import Count
from django.utils import timezone


def resolve_duplicate_open_badges(apps, schema_editor):
    Badge = apps.get_model("ai_agents", "Badge")
    duplicate_groups = (
        Badge.objects.filter(resolved_at__isnull=True)
        .values("rule_key", "content_type_id", "object_id")
        .annotate(count=Count("id"))
        .filter(count__gt=1)
    )

    for group in duplicate_groups.iterator():
        duplicates = Badge.objects.filter(
            rule_key=group["rule_key"],
            content_type_id=group["content_type_id"],
            object_id=group["object_id"],
            resolved_at__isnull=True,
        ).order_by("created_at", "pk")
        keep_id = duplicates.values_list("pk", flat=True).first()
        duplicates.exclude(pk=keep_id).update(
            resolved_at=timezone.now(),
            resolution_method="auto",
            resolution_note="Automatically closed as a duplicate open badge.",
        )


class Migration(migrations.Migration):
    dependencies = [
        ("ai_agents", "0020_merge_0019_add_badge_snooze_count_0019_audit_system"),
    ]

    operations = [
        migrations.RunPython(
            resolve_duplicate_open_badges,
            migrations.RunPython.noop,
        ),
        migrations.AddConstraint(
            model_name="badge",
            constraint=models.UniqueConstraint(
                fields=("rule_key", "content_type", "object_id"),
                condition=models.Q(resolved_at__isnull=True),
                name="unique_open_badge_per_rule_object",
            ),
        ),
    ]
