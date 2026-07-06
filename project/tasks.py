from celery import shared_task
from django.db.models import F
from django.db.models.functions import Now
from project.models import Task
from project.models.task import TimeTracker


@shared_task
def stop_all_running_timers():
    """
    Stop all running timers for tasks, subtasks, and task revisions.
    Uses Django ORM for better maintainability and safety.
    """
    updated_count = Task.objects.filter(
        is_timer_running=True, timer_started_at__isnull=False
    ).update(
        timer_elapsed=F("timer_elapsed") + (Now() - F("timer_started_at")),
        timer_started_at=None,
        is_timer_running=False,
    )
    updated_tracker_count = TimeTracker.objects.filter(
        is_active=True
    ).update(
        total_duration=F("total_duration") + (Now() - F("started_at")),
        started_at=None,
        is_active=False,
    )

    return f"Stopped {updated_count} running timers for tasks and {updated_tracker_count} for time trackers."


@shared_task
def generate_recurring_tasks():
    """Create task instances for active recurrence schedules that are due."""
    from project.services.task_recurrence import generate_due_instances

    created = generate_due_instances()
    return f"Created {created} recurring task instance(s)."
