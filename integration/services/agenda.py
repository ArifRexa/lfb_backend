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

    @classmethod
    def _get_workload_summary(cls, user):
        """
        This week's estimated load vs capacity for agenda briefings.

        Period is the current Mon–Sun week. Hours use the same rules as the
        swimlane (active tasks, subtask rollup, block_frees_capacity).
        """
        from project.services.workload import summarize_user_workload

        today = timezone.now().date()
        week_start = today - timedelta(days=today.weekday())
        week_end = week_start + timedelta(days=6)
        summary = summarize_user_workload(user, week_start, week_end)
        return {
            "week_start": summary["period_start"],
            "week_end": summary["period_end"],
            "estimated_hours": summary["estimated_hours"],
            "capacity_hours": summary["capacity_hours"],
            "weekly_capacity_hours": summary["weekly_capacity_hours"],
            "non_scout_hours": summary["non_scout_hours"],
            "utilization_pct": summary["utilization_pct"],
            "available_hours": summary["available_hours"],
            "over_capacity_hours": summary["over_capacity_hours"],
            "status": summary["status"],
            "heaviest_day": summary["heaviest_day"],
        }

    @classmethod
    def build_full_agenda(cls, user):
        yesterday = timezone.now() - timedelta(days=1)
        return {
            "action_items": cls._get_action_item_badges(user, since=yesterday),
            "tasks": cls._get_tasks_summary(user, week_range=True),
            "emails": cls._get_email_status(user),
            "learning": cls._get_learning_stats(days_back=7),
            "projects": cls._get_project_health(user),
            "workload": cls._get_workload_summary(user),
        }

    @classmethod
    def build_lite_agenda(cls, user):
        yesterday = timezone.now() - timedelta(days=1)
        return {
            "action_items": cls._get_action_item_badges(user, since=yesterday),
            "tasks": cls._get_tasks_summary(user, week_range=False),
            "emails": cls._get_email_status(user),
            "workload": cls._get_workload_summary(user),
        }

    @classmethod
    def has_actionable_items(cls, agenda):
        ai = agenda.get("action_items", {})
        total_badges = ai.get("email", {}).get("count", 0) + ai.get("fireflies", {}).get("count", 0)
        tasks = agenda.get("tasks", {})
        task_count = (
            tasks.get("due_this_week", {}).get("count", 0)
            + tasks.get("due_today", {}).get("count", 0)
            + tasks.get("overdue", {}).get("count", 0)
        )
        email_count = agenda.get("emails", {}).get("unrouted_count", 0)
        return (total_badges + task_count + email_count) > 0

    @classmethod
    def format_agenda_text(cls, agenda, scope):
        lines = []
        today_str = timezone.now().strftime("%B %d")

        if scope == "full":
            lines.append(f"\U0001f4cb Weekly Agenda — {today_str}")
        else:
            lines.append(f"\U0001f4cb Daily Briefing — {today_str}")

        # Action items
        ai = agenda.get("action_items", {})
        email_c = ai.get("email", {}).get("count", 0)
        ff_c = ai.get("fireflies", {}).get("count", 0)
        total = email_c + ff_c
        parts = []
        if email_c:
            parts.append(f"{email_c} email")
        if ff_c:
            parts.append(f"{ff_c} meetings")
        source_str = f" ({', '.join(parts)})" if parts else ""

        if scope == "lite":
            new_email = ai.get("email", {}).get("new_count", 0)
            new_ff = ai.get("fireflies", {}).get("new_count", 0)
            new_total = new_email + new_ff
            lines.append(f"\n\U0001f514 Action Items: {total} pending (+{new_total} new)")
            for src in ("email", "fireflies"):
                for item in ai.get(src, {}).get("items", [])[:2]:
                    if item.get("age_days", 99) <= 1:
                        lines.append(f"  New: \"{item['title']}\" ({src})")
        else:
            lines.append(f"\n\U0001f514 Action Items: {total} pending{source_str}")
            shown = 0
            for src in ("email", "fireflies"):
                for item in ai.get(src, {}).get("items", []):
                    if shown >= 3:
                        break
                    lines.append(f"  {item['priority'].title()}: \"{item['title']}\" ({src}, {item['age_days']}d old)")
                    shown += 1
            remaining = total - shown
            if remaining > 0:
                lines.append(f"  + {remaining} more")

        # Tasks
        tasks = agenda.get("tasks", {})
        overdue_c = tasks.get("overdue", {}).get("count", 0)
        if scope == "full":
            week_c = tasks.get("due_this_week", {}).get("count", 0)
            lines.append(f"\n\U0001f4cc Tasks This Week: {week_c} due ({overdue_c} overdue)")
            for item in tasks.get("overdue", {}).get("items", [])[:2]:
                lines.append(f"  OVERDUE: \"{item['name']}\" (due {item['due_date']})")
            for item in tasks.get("due_this_week", {}).get("items", [])[:3]:
                lines.append(f"  {item['due']}: \"{item['name']}\"")
            total_shown = min(2, overdue_c) + min(3, week_c)
            remaining = (week_c + overdue_c) - total_shown
            if remaining > 0:
                lines.append(f"  + {remaining} more")
        else:
            today_c = tasks.get("due_today", {}).get("count", 0)
            lines.append(f"\n\U0001f4cc Today: {today_c} tasks due, {overdue_c} overdue")
            for item in tasks.get("due_today", {}).get("items", [])[:3]:
                lines.append(f"  \"{item['name']}\"")

        # Emails (both scopes, brief)
        emails = agenda.get("emails", {})
        unrouted = emails.get("unrouted_count", 0)
        if unrouted > 0:
            lines.append(f"\n\U0001f4e7 Emails: {unrouted} unrouted")

        # Workload (Throttle B9)
        workload = agenda["workload"]
        est = workload["estimated_hours"]
        cap = workload["capacity_hours"]
        available = workload["available_hours"]
        over = workload["over_capacity_hours"]
        if over > 0:
            room = f"{over:g}h over capacity"
        else:
            room = f"room for {available:g}h unplanned"
        lines.append(
            f"\n\u23f1\ufe0f Workload: {est:g}h estimated / {cap:g}h capacity — {room}"
        )
        heaviest = workload.get("heaviest_day")
        if heaviest and scope == "full":
            lines.append(
                f"  Heaviest day: {heaviest['date']} ({heaviest['hours']:g}h)"
            )

        # Full-only sections
        if scope == "full":
            learning = agenda.get("learning", {})
            deact = learning.get("deactivated_count", 0)
            trusted = learning.get("trusted_domains", 0)
            noisy = learning.get("noisy_domains", 0)
            if deact or trusted or noisy:
                lines.append(f"\n\U0001f4ca Learning: {deact} sender deactivated, {trusted} trusted domains, {noisy} noisy domains")

            projects = agenda.get("projects", {})
            at_risk_c = projects.get("at_risk_count", 0)
            if at_risk_c > 0:
                lines.append(f"\n⚠️ Projects: {at_risk_c} at risk")
                for p in projects.get("at_risk", [])[:3]:
                    lines.append(f"  \"{p['name']}\" — deadline {p['due_date']}, {p['incomplete_tasks']}/{p['total_tasks']} tasks incomplete")

        text = "\n".join(lines)
        if len(text) > 2000:
            text = text[:1950] + "\n  ... (truncated)"
        return text
