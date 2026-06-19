from django.utils import timezone


class WeeklyAgendaService:
    """Aggregates cross-system data into weekly/daily agenda summaries."""

    @classmethod
    def _get_action_item_badges(cls, user, since=None):
        from ai_agents.models import ActionItemBadge

        qs = ActionItemBadge.objects.filter(
            owner=user,
            action_status__in=("pending", "snoozed"),
            resolved_at__isnull=True,
        )

        result = {}
        for source in ("email", "fireflies"):
            source_qs = qs.filter(source=source).order_by("-priority", "-created_at")
            items = []
            for b in source_qs[:5]:
                age_days = (timezone.now() - b.created_at).days
                items.append({
                    "id": b.id,
                    "title": b.title,
                    "priority": b.priority,
                    "age_days": age_days,
                    "source": source,
                })
            entry = {"count": source_qs.count(), "items": items}
            if since is not None:
                entry["new_count"] = source_qs.filter(created_at__gte=since).count()
            result[source] = entry

        return result
