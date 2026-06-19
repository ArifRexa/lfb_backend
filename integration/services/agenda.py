from datetime import timedelta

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

    TERMINAL_STATUSES = ("completed", "cancelled", "archived")

    @classmethod
    def _get_tasks_summary(cls, user, week_range=False):
        from project.models import Task
        from project.constants import TaskStatusChoices

        now = timezone.now()
        today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        today_end = today_start + timedelta(days=1)

        base_qs = Task.objects.filter(
            assignee=user,
        ).exclude(
            status__in=[TaskStatusChoices.COMPLETED, TaskStatusChoices.CANCELLED, TaskStatusChoices.ARCHIVED],
        ).select_related("project")

        result = {}

        if week_range:
            week_end = today_start + timedelta(days=7)
            due_qs = base_qs.filter(due_at__gte=today_start, due_at__lt=week_end).order_by("due_at")
            items = []
            for t in due_qs[:10]:
                due_date = t.due_at.date() if t.due_at else None
                label = "Today" if due_date == now.date() else str(due_date)
                items.append({"id": t.id, "name": t.name, "due": label, "project": t.project.name if t.project else None})
            result["due_this_week"] = {"count": due_qs.count(), "items": items}
        else:
            due_qs = base_qs.filter(due_at__gte=today_start, due_at__lt=today_end).order_by("due_at")
            items = [{"id": t.id, "name": t.name, "project": t.project.name if t.project else None} for t in due_qs[:10]]
            result["due_today"] = {"count": due_qs.count(), "items": items}

        overdue_qs = base_qs.filter(due_at__lt=today_start).order_by("due_at")
        overdue_items = []
        cap = 5 if week_range else 3
        for t in overdue_qs[:cap]:
            due_date = t.due_at.date() if t.due_at else None
            overdue_items.append({
                "id": t.id, "name": t.name,
                "due_date": str(due_date),
                "days_overdue": (now.date() - due_date).days if due_date else None,
                "project": t.project.name if t.project else None,
            })
        result["overdue"] = {"count": overdue_qs.count(), "items": overdue_items}

        return result

    @classmethod
    def _get_email_status(cls, user):
        from integration.models import GmailEmail, GmailAccount
        from integration.models.gmail import RoutingStatus

        account_ids = GmailAccount.objects.filter(user=user).values_list("id", flat=True)
        unrouted_qs = GmailEmail.objects.filter(
            gmail_account_id__in=account_ids,
            routing_status=RoutingStatus.UNROUTED,
        ).order_by("received_at")

        samples = []
        for e in unrouted_qs[:3]:
            samples.append({"id": e.id, "subject": e.subject, "sender": e.sender_email})

        return {
            "unrouted_count": unrouted_qs.count(),
            "unrouted_samples": samples,
        }
