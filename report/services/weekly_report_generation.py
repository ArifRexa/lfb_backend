import datetime

from django.db.models import Q
from django.utils import timezone

from project.constants import TaskStatusChoices
from project.models import Task
from report.models import WeeklyStatusReport, WeeklyStatusReportItem


def build_weekly_report_from_tasks(report: WeeklyStatusReport):
    task_date_status_q = Q()
    start = report.start_date
    end = report.end_date

    for status in TaskStatusChoices:
        task_date_status_q |= Q(**{f"{status}_at__date__range": (start, end)})

    PRIORITY = [
        "draft",
        "awaiting_approval",
        "pending",
        "paused",
        "blocked",
        "in_progress",
        "revisions_required",
        "submitted",
        "review",
        "completed",
        "cancelled",
        "archived",
    ]
    rank = {status: i for i, status in enumerate(PRIORITY)}
    labels = dict(TaskStatusChoices.choices)

    to_create = []

    tasks = Task.objects.filter(task_date_status_q)

    for task in tasks.iterator():
        best = None
        section = "moved"
        for status in TaskStatusChoices.values:
            value = getattr(task, f"{status}_at")
            if not value:
                continue
            changed_on = timezone.localdate(value)
            if not (start <= changed_on <= end):
                continue
            if best is None or rank[status] > rank[best[0]]:
                best = (status, value)
        if not best:
            continue
        status, value = best
        text = f"""{task.name} moved to {labels[status]}"""

        if task.status == TaskStatusChoices.REVIEW:
            section = "client_awaiting"
        elif task.status == TaskStatusChoices.PENDING:
            section = "up_next"
        elif task.status in [TaskStatusChoices.BLOCKED, TaskStatusChoices.PAUSED]:
            section = "blocked"
        weekly_report_item = WeeklyStatusReportItem(
            report=report,
            task=task,
            comment=text,
            client=task.project.client,
            section=section,
            content_object=task,
            action_performed_on=value,
        )

        to_create.append(weekly_report_item)

    return to_create


def create_weekly_status_report(
    weekly_status_report: WeeklyStatusReport,
    start_date: datetime.date | None = None,
    end_date: datetime.date | None = None,
) -> WeeklyStatusReport:
    if not (start_date or weekly_status_report.start_date) or not (
        end_date or weekly_status_report.end_date
    ):
        today = timezone.localdate()
        start_date = today - datetime.timedelta(days=today.weekday())
        end_date = start_date + datetime.timedelta(days=6)
        weekly_status_report.start_date = start_date
        weekly_status_report.end_date = end_date

    to_create_tasks = build_weekly_report_from_tasks(weekly_status_report)

    contributing_factors = {
        "tasks": len(to_create_tasks),
    }
    weekly_status_report.contributing_factors = contributing_factors
    weekly_status_report.save()
    WeeklyStatusReportItem.objects.bulk_create(to_create_tasks)
    return weekly_status_report
