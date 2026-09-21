"""
Occurrence math, preview text and instance generation for recurring tasks.

A `TaskRecurrence` stores the schedule; this module knows how to walk the
schedule forward, render a human preview ("This task will recur every other
Monday starting Jul 14.") and clone the template task into a new instance.
"""

import calendar
from datetime import datetime, timedelta

from django.utils import timezone

from project.constants import (
    TaskRecurrenceFrequencyChoices as Freq,
    TaskRecurrenceStatusChoices,
    TaskRecurrenceUnitChoices as Unit,
    TaskStatusChoices,
)

# Safety cap when catching up missed occurrences in one sweep.
MAX_CATCHUP_INSTANCES = 30


def _add_months(dt: datetime, months: int, anchor_day: int) -> datetime:
    """Add `months` to `dt`, keeping `anchor_day` (clamped to month length)."""
    month_index = dt.year * 12 + (dt.month - 1) + months
    year, month = divmod(month_index, 12)
    month += 1
    day = min(anchor_day, calendar.monthrange(year, month)[1])
    return dt.replace(year=year, month=month, day=day)


def _next_weekday(dt: datetime) -> datetime:
    """Next Mon-Fri day strictly after `dt` (same time of day)."""
    dt = dt + timedelta(days=1)
    while dt.weekday() > 4:  # 5=Sat, 6=Sun
        dt += timedelta(days=1)
    return dt


def align_first_occurrence(recurrence, occurrence: datetime) -> datetime:
    """Nudge the anchor onto a valid day (only weekdays mode needs this)."""
    if recurrence.frequency == Freq.WEEKDAYS and occurrence.weekday() > 4:
        return _next_weekday(occurrence)
    return occurrence


def next_occurrence_after(recurrence, occurrence: datetime) -> datetime | None:
    """The occurrence following `occurrence` for this schedule, or None."""
    freq = recurrence.frequency
    if freq == Freq.DAILY:
        return occurrence + timedelta(days=1)
    if freq == Freq.WEEKDAYS:
        return _next_weekday(occurrence)
    if freq == Freq.WEEKLY:
        return occurrence + timedelta(weeks=1)
    if freq == Freq.BIWEEKLY:
        return occurrence + timedelta(weeks=2)
    if freq == Freq.MONTHLY:
        return _add_months(occurrence, 1, recurrence.starts_at.day)
    if freq == Freq.CUSTOM:
        interval = max(recurrence.interval, 1)
        if recurrence.unit == Unit.DAYS:
            return occurrence + timedelta(days=interval)
        if recurrence.unit == Unit.WEEKS:
            return occurrence + timedelta(weeks=interval)
        if recurrence.unit == Unit.MONTHS:
            return _add_months(occurrence, interval, recurrence.starts_at.day)
    return None


def build_preview_text(
    *,
    frequency: str,
    starts_at: datetime,
    ends_at: datetime | None = None,
    interval: int = 1,
    unit: str = Unit.WEEKS,
) -> str:
    """Human-readable summary, e.g.

    "This task will recur every other Monday starting Jul 14."
    """
    def _localize(dt: datetime) -> datetime:
        return timezone.localtime(dt) if timezone.is_aware(dt) else dt

    def _fmt(dt: datetime) -> str:
        # "%-d" is not portable (fails on Windows), so build "Jul 14" manually
        return f"{dt.strftime('%b')} {dt.day}"

    starts_local = _localize(starts_at)
    weekday = starts_local.strftime("%A")
    start_str = _fmt(starts_local)

    if frequency == Freq.DAILY:
        phrase = "every day"
    elif frequency == Freq.WEEKDAYS:
        phrase = "every weekday (Mon-Fri)"
    elif frequency == Freq.WEEKLY:
        phrase = f"every {weekday}"
    elif frequency == Freq.BIWEEKLY:
        phrase = f"every other {weekday}"
    elif frequency == Freq.MONTHLY:
        phrase = f"on day {starts_local.day} of every month"
    else:  # custom
        interval = max(interval, 1)
        unit_label = {
            Unit.DAYS.value: "day",
            Unit.WEEKS.value: "week",
            Unit.MONTHS.value: "month",
        }.get(unit, "week")
        if interval == 1:
            phrase = f"every {unit_label}"
        else:
            phrase = f"every {interval} {unit_label}s"

    text = f"This task will recur {phrase} starting {start_str}"
    if ends_at:
        text += f" until {_fmt(_localize(ends_at))}"
    return text + "."


def preview_for(recurrence) -> str:
    return build_preview_text(
        frequency=recurrence.frequency,
        starts_at=recurrence.starts_at,
        ends_at=recurrence.ends_at,
        interval=recurrence.interval,
        unit=recurrence.unit,
    )


def upcoming_occurrences(recurrence, count: int = 5) -> list[datetime]:
    """The next `count` occurrence datetimes (for schedule-picker previews)."""
    occurrences = []
    occurrence = align_first_occurrence(
        recurrence, recurrence.next_occurrence_at or recurrence.starts_at
    )
    while occurrence and len(occurrences) < count:
        if recurrence.ends_at and occurrence > recurrence.ends_at:
            break
        occurrences.append(occurrence)
        occurrence = next_occurrence_after(recurrence, occurrence)
    return occurrences


def create_instance(recurrence, occurrence_at: datetime):
    """Clone the template task as a new pending instance due at `occurrence_at`."""
    from project.models import Task

    template: Task = recurrence.template_task
    instance = Task.objects.create(
        name=template.name,
        description=template.description,
        project=template.project,
        section=template.section,
        assignee=template.assignee,
        assigned_by=template.assigned_by,
        priority=template.priority,
        is_timer_billable=template.is_timer_billable,
        status=TaskStatusChoices.PENDING,
        start_at=occurrence_at,
        due_at=occurrence_at,
        created_by=template.created_by,
        recurrence_source=recurrence,
        # Throttle A3: inherit estimation fields from the template
        estimated_hours=template.estimated_hours,
        task_type=template.task_type,
        complexity=template.complexity,
    )
    return instance


def generate_due_instances(now=None) -> int:
    """
    Create task instances for every active recurrence whose next occurrence
    has arrived. Returns the number of instances created.
    """
    from project.models.task import TaskRecurrence

    now = now or timezone.now()
    created = 0

    due_recurrences = TaskRecurrence.objects.filter(
        status=TaskRecurrenceStatusChoices.ACTIVE,
        next_occurrence_at__isnull=False,
        next_occurrence_at__lte=now,
    ).select_related("template_task")

    for recurrence in due_recurrences:
        occurrence = recurrence.next_occurrence_at
        generated = 0
        while (
            occurrence is not None
            and occurrence <= now
            and generated < MAX_CATCHUP_INSTANCES
        ):
            if recurrence.ends_at and occurrence > recurrence.ends_at:
                break
            create_instance(recurrence, occurrence)
            generated += 1
            occurrence = next_occurrence_after(recurrence, occurrence)

        if generated:
            recurrence.count_generated += generated
            recurrence.last_generated_at = now
            created += generated

        if occurrence is None or (recurrence.ends_at and occurrence > recurrence.ends_at):
            recurrence.status = TaskRecurrenceStatusChoices.COMPLETED
            recurrence.next_occurrence_at = None
        else:
            recurrence.next_occurrence_at = occurrence

        recurrence.save(
            update_fields=[
                "count_generated",
                "last_generated_at",
                "status",
                "next_occurrence_at",
                "updated_at",
            ]
        )

    return created
