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
    timer_models = [Task, SubTask, TaskRevision]

    total_updated = 0

    for model in timer_models:
        # Use Django's update() method to atomically update the timer fields
        # This is equivalent to the original raw SQL but safer and more maintainable
        updated_count = model.objects.filter(
            is_timer_running=True,
            timer_started_at__isnull=False
        ).update(
            timer_elapsed=F('timer_elapsed') + (Now() - F('timer_started_at')),
            timer_started_at=None,
            is_timer_running=False
        )
        
        total_updated += updated_count

    return f"Stopped {total_updated} running timers across all timer-enabled models"