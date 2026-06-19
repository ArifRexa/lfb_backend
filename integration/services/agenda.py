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

    @classmethod
    def _get_learning_stats(cls, days_back=7):
        from django.db.models import Sum
        from integration.models import SenderProjectMapping
        from integration.models.extraction_feedback import ExtractionFeedback

        cutoff = timezone.now() - timedelta(days=days_back)

        deactivated = SenderProjectMapping.objects.filter(
            is_active=False,
            updated_at__gte=cutoff,
        ).count()

        domain_stats = (
            ExtractionFeedback.objects.values("sender_domain")
            .annotate(
                total_accepted=Sum("items_accepted"),
                total_rejected=Sum("items_rejected"),
            )
            .filter(total_accepted__gt=0)
        )

        trusted = 0
        noisy = 0
        for d in domain_stats:
            total = (d["total_accepted"] or 0) + (d["total_rejected"] or 0)
            if total < 3:
                continue
            rate = (d["total_accepted"] or 0) / total
            if rate >= 0.8:
                trusted += 1
            elif rate < 0.3:
                noisy += 1

        return {
            "deactivated_count": deactivated,
            "trusted_domains": trusted,
            "noisy_domains": noisy,
        }

    @classmethod
    def _get_project_health(cls, user):
        from project.models import Task, Project
        from project.constants import TaskStatusChoices, ProjectStatusChoices

        today = timezone.now().date()
        week_end = today + timedelta(days=7)

        at_risk_qs = Project.objects.filter(
            est_end_date__gte=today,
            est_end_date__lte=week_end,
        ).exclude(
            status__in=[ProjectStatusChoices.COMPLETED, ProjectStatusChoices.CANCELLED, ProjectStatusChoices.ARCHIVED],
        )

        at_risk = []
        for p in at_risk_qs[:3]:
            total = p.tasks.count()
            incomplete = p.tasks.exclude(
                status__in=[TaskStatusChoices.COMPLETED, TaskStatusChoices.CANCELLED],
            ).count()
            at_risk.append({
                "id": p.id,
                "name": p.name,
                "code": p.code,
                "due_date": str(p.est_end_date),
                "total_tasks": total,
                "incomplete_tasks": incomplete,
            })

        blocked_count = Task.objects.filter(
            assignee=user,
            status=TaskStatusChoices.BLOCKED,
        ).count()

        return {
            "at_risk_count": at_risk_qs.count(),
            "at_risk": at_risk,
            "blocked_count": blocked_count,
        }
