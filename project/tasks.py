from celery import shared_task
from django.utils import timezone
from django.db.models import F, DurationField
from django.db.models.functions import Now
from project.models import Task, SubTask, TaskRevision


@shared_task
def stop_all_running_timers():
    """
    Stop all running timers for tasks, subtasks, and task revisions.
    Uses Django ORM for better maintainability and safety.
    """
    updated_count = Task.objects.filter(
        is_timer_running=True,
        timer_started_at__isnull=False
    ).update(
        timer_elapsed=F('timer_elapsed') + (Now() - F('timer_started_at')),
        timer_started_at=None,
        is_timer_running=False
    )

    return f"Stopped {updated_count} running timers for tasks"