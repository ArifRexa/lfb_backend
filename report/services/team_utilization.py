"""Team utilization aggregation and person-level revenue attribution.

Billable time is intentionally defined by the report requirement rather than
the legacy task billing flags: tracked time is billable whenever the effective
task project has a client. Issued invoice revenue is allocated first to a
project by the existing profitability service, then among people in proportion
to their tracked billable hours on that project during the selected period.

TEAM-2's OOO model is not available in this repository. To avoid coupling this
report to a guessed schema, ``settings.TEAM_UTILIZATION_OOO_PROVIDER`` may point
to a callable with this contract::

    provider(date_from=date, date_to=date, user_ids=[...]) -> iterable

Each returned item must contain ``user_id``, ``date``, and ``hours`` (either a
mapping or an object with those attributes). The report caps combined OOO
deductions at eight hours per weekday. When no provider is configured, the
response includes an explicit warning and uses the default weekday capacity.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from typing import Any, Iterable

from django.conf import settings
from django.db.models import Q
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.utils.module_loading import import_string

from billing.services.client_profitability import ClientProfitabilityReportService
from project.models import TimeTracker
from user.constants import DashboardRoleChoices, UserRoleChoices
from user.models import User

logger = logging.getLogger(__name__)

ZERO = Decimal("0.000")
HOUR_QUANTUM = Decimal("0.01")
RATE_QUANTUM = Decimal("0.01")
MONEY_QUANTUM = Decimal("0.001")
DEFAULT_DAILY_HOURS = Decimal("8.00")
DEFAULT_WEEKLY_HOURS = Decimal("40.00")
TARGET_UTILIZATION_RATE = Decimal("75.00")
SIGNIFICANTLY_BELOW_RATE = Decimal("50.00")
OVERLOADED_RATE = Decimal("90.00")
STATUS_LABELS = {
    "above_target": "At or Above Target",
    "below_target": "Below Target",
    "significantly_below_target": "Significantly Below Target",
    "leadership": "Leadership",
    "not_applicable": "Not Applicable",
}

EXTERNAL_ROLES = {
    UserRoleChoices.CLIENT,
    UserRoleChoices.COMPANY_ADMIN,
    UserRoleChoices.COMPANY_MANAGER,
}
LEADERSHIP_DASHBOARD_ROLES = {
    DashboardRoleChoices.MICHAEL_CEO,
    DashboardRoleChoices.ANDY_STRATEGY_LEAD,
}
DEFAULT_LEADERSHIP_EMAILS = {
    "andy@wearelfb.com",
    "michael@wearelfb.com",
}


def rounded(value: Any, quantum: Decimal = HOUR_QUANTUM) -> Decimal:
    if value is None:
        return ZERO
    if not isinstance(value, Decimal):
        value = Decimal(str(value))
    return value.quantize(quantum, rounding=ROUND_HALF_UP)


def safe_rate(numerator: Decimal, denominator: Decimal) -> Decimal | None:
    if denominator <= ZERO:
        return None
    return rounded((numerator / denominator) * Decimal("100"), RATE_QUANTUM)


def average_rate(rates: Iterable[Decimal | None]) -> Decimal | None:
    present = [rate for rate in rates if rate is not None]
    if not present:
        return None
    return rounded(sum(present, ZERO) / Decimal(len(present)), RATE_QUANTUM)


def allocate_revenue_by_hours(
    amount: Decimal,
    weights: Iterable[tuple[int, Decimal]],
) -> list[tuple[int, Decimal]]:
    """Allocate money-quantum-rounded revenue without rounding hour weights."""

    amount = rounded(amount, MONEY_QUANTUM)
    targets = [(target, weight) for target, weight in weights if weight > ZERO]
    if not targets:
        return []
    if len(targets) == 1:
        return [(targets[0][0], amount)]

    total_weight = sum((weight for _target, weight in targets), ZERO)
    sign = Decimal("-1") if amount < ZERO else Decimal("1")
    total_units = int((abs(amount) / MONEY_QUANTUM).to_integral_value())
    bases: list[int] = []
    remainders: list[tuple[Decimal, int]] = []
    for index, (_target, weight) in enumerate(targets):
        exact_units = Decimal(total_units) * weight / total_weight
        base_units = int(exact_units.to_integral_value(rounding=ROUND_DOWN))
        bases.append(base_units)
        remainders.append((exact_units - Decimal(base_units), index))

    for _remainder, index in sorted(remainders, key=lambda item: (-item[0], item[1]))[
        : total_units - sum(bases)
    ]:
        bases[index] += 1
    return [
        (target, rounded(sign * Decimal(base_units) * MONEY_QUANTUM, MONEY_QUANTUM))
        for (target, _weight), base_units in zip(targets, bases, strict=True)
    ]


def status_for_rate(
    rate: Decimal | None, *, leadership: bool = False
) -> tuple[str, str]:
    if leadership:
        return "leadership", "neutral"
    if rate is None:
        return "not_applicable", "neutral"
    if rate >= TARGET_UTILIZATION_RATE:
        return "above_target", "green"
    if rate >= SIGNIFICANTLY_BELOW_RATE:
        return "below_target", "yellow"
    return "significantly_below_target", "red"


def is_partial_month(date_from: date, date_to: date) -> bool:
    return date_from != month_start(date_from) or date_to != (
        next_month(month_start(date_to)) - timedelta(days=1)
    )


def month_start(value: date) -> date:
    return value.replace(day=1)


def next_month(value: date) -> date:
    if value.month == 12:
        return date(value.year + 1, 1, 1)
    return date(value.year, value.month + 1, 1)


def month_ranges(date_from: date, date_to: date) -> list[tuple[date, date]]:
    ranges: list[tuple[date, date]] = []
    cursor = month_start(date_from)
    while cursor <= date_to:
        end = next_month(cursor) - timedelta(days=1)
        ranges.append((max(cursor, date_from), min(end, date_to)))
        cursor = next_month(cursor)
    return ranges


def weekday_count(date_from: date, date_to: date) -> int:
    if date_to < date_from:
        return 0
    day_count = (date_to - date_from).days + 1
    whole_weeks, remaining_days = divmod(day_count, 7)
    return (whole_weeks * 5) + sum(
        1 for offset in range(remaining_days) if (date_from.weekday() + offset) % 7 < 5
    )


def tracker_hours(
    tracker: TimeTracker,
    now: datetime,
    local_today: date,
    report_date: date,
) -> tuple[Decimal, str | None]:
    duration = tracker.total_duration or timedelta(0)
    live_timer_issue = None
    if tracker.is_active:
        if not tracker.started_at:
            live_timer_issue = "missing_start"
        elif report_date != local_today:
            live_timer_issue = "stale"
        else:
            current_timezone = timezone.get_current_timezone()
            started_at = tracker.started_at
            if timezone.is_naive(started_at):
                started_at = timezone.make_aware(started_at, current_timezone)
            day_start = timezone.make_aware(
                datetime.combine(local_today, time.min), current_timezone
            )
            day_end = timezone.make_aware(
                datetime.combine(local_today + timedelta(days=1), time.min),
                current_timezone,
            )
            elapsed = min(now, day_end) - max(started_at, day_start)
            if elapsed > timedelta(0):
                duration += elapsed
    return (
        Decimal(str(duration.total_seconds())) / Decimal("3600"),
        live_timer_issue,
    )


def tracker_report_date(tracker: TimeTracker, local_today: date) -> date:
    """Correct the UTC date used when a live timer began today locally."""

    if not tracker.is_active or not tracker.started_at:
        return tracker.date
    current_timezone = timezone.get_current_timezone()
    started_at = tracker.started_at
    if timezone.is_naive(started_at):
        started_at = timezone.make_aware(started_at, current_timezone)
    if timezone.localtime(started_at, current_timezone).date() == local_today:
        return local_today
    return tracker.date


def is_leadership_member(member: User) -> bool:
    configured_emails = getattr(
        settings,
        "TEAM_UTILIZATION_LEADERSHIP_EMAILS",
        DEFAULT_LEADERSHIP_EMAILS,
    )
    if isinstance(configured_emails, str):
        configured_emails = configured_emails.split(",")
    leadership_emails = {
        str(email).strip().lower() for email in configured_emails if str(email).strip()
    }
    return bool(
        member.role == UserRoleChoices.OWNER
        or member.dashboard_role in LEADERSHIP_DASHBOARD_ROLES
        or (member.email or "").lower() in leadership_emails
    )


@dataclass
class TeamUtilizationReportResult:
    period: dict[str, Any]
    target: dict[str, Any]
    availability: dict[str, Any]
    revenue_attribution: dict[str, Any]
    team_average: dict[str, Any]
    leadership_summary: dict[str, Any]
    results: list[dict[str, Any]]
    warnings: list[dict[str, Any]]

    def as_dict(self) -> dict[str, Any]:
        return {
            "period": self.period,
            "target": self.target,
            "availability": self.availability,
            "revenue_attribution": self.revenue_attribution,
            "team_average": self.team_average,
            "leadership_summary": self.leadership_summary,
            "results": self.results,
            "warnings": self.warnings,
        }


class TeamUtilizationReportService:
    """Build an unpaginated utilization report for active internal users."""

    def __init__(
        self,
        *,
        date_from: date,
        date_to: date,
        period_selection: str = "custom",
        period_label: str = "",
    ) -> None:
        self.date_from = date_from
        self.date_to = date_to
        self.period_selection = period_selection
        self.period_label = period_label or f"{date_from:%b %d, %Y}–{date_to:%b %d, %Y}"
        self.warnings: list[dict[str, Any]] = []
        self._warning_keys: set[tuple[str, str]] = set()

    def _warn(self, code: str, message: str, **extra: Any) -> None:
        key = (code, message)
        if key in self._warning_keys:
            return
        self._warning_keys.add(key)
        self.warnings.append(
            {
                "code": code,
                "message": message,
                "count": extra.pop("count", None),
                "amount": extra.pop("amount", None),
                **extra,
            }
        )

    def _load_members(self) -> list[User]:
        return list(
            User.objects.filter(is_active=True)
            .exclude(role__in=EXTERNAL_ROLES)
            .exclude(role="")
            .order_by("name", "id")
        )

    @staticmethod
    def _ooo_value(item: Any, field: str) -> Any:
        if isinstance(item, Mapping):
            return item.get(field)
        return getattr(item, field, None)

    def _load_ooo_hours(
        self,
        member_ids: list[int],
    ) -> tuple[dict[tuple[int, date], Decimal], dict[str, Any]]:
        provider_path = getattr(settings, "TEAM_UTILIZATION_OOO_PROVIDER", "")
        metadata = {
            "ooo_applied": False,
            "ooo_source": provider_path or None,
        }
        if not provider_path:
            self._warn(
                "ooo_data_unavailable",
                "TEAM-2 OOO data is not configured; available hours do not include OOO deductions.",
            )
            return {}, metadata

        try:
            provider = import_string(provider_path)
            provided_items = provider(
                date_from=self.date_from,
                date_to=self.date_to,
                user_ids=member_ids,
            )
            items = [] if provided_items is None else list(provided_items)
        except Exception:  # noqa: BLE001 - a report warning is safer than silent bad data
            logger.exception("Team utilization OOO provider failed")
            self._warn(
                "ooo_provider_failed",
                "TEAM-2 OOO data could not be loaded; available hours do not include OOO deductions.",
            )
            return {}, metadata

        allowed_ids = set(member_ids)
        raw_by_day: dict[tuple[int, date], Decimal] = defaultdict(Decimal)
        invalid_count = 0
        for item in items:
            try:
                user_id = self._ooo_value(item, "user_id")
                unavailable_date = self._ooo_value(item, "date")
                hours = self._ooo_value(item, "hours")
            except Exception:  # noqa: BLE001 - one malformed external row is skipped
                invalid_count += 1
                continue
            if isinstance(unavailable_date, str):
                unavailable_date = parse_date(unavailable_date)
            try:
                user_id = int(user_id)
                hours = Decimal(str(hours))
            except (TypeError, ValueError, ArithmeticError):
                invalid_count += 1
                continue
            if isinstance(unavailable_date, datetime):
                unavailable_date = unavailable_date.date()
            if (
                user_id not in allowed_ids
                or not isinstance(unavailable_date, date)
                or unavailable_date < self.date_from
                or unavailable_date > self.date_to
                or unavailable_date.weekday() >= 5
                or not hours.is_finite()
                or hours <= ZERO
            ):
                invalid_count += 1
                continue
            raw_by_day[(user_id, unavailable_date)] += hours

        capped: dict[tuple[int, date], Decimal] = {}
        capped_count = 0
        for key, hours in raw_by_day.items():
            if hours > DEFAULT_DAILY_HOURS:
                capped_count += 1
            capped[key] = rounded(min(hours, DEFAULT_DAILY_HOURS))

        if invalid_count:
            self._warn(
                "invalid_ooo_records",
                f"{invalid_count} invalid or out-of-scope OOO record(s) were ignored.",
                count=invalid_count,
            )
        if capped_count:
            self._warn(
                "ooo_hours_capped",
                f"OOO deductions were capped at 8 hours on {capped_count} user-day(s).",
                count=capped_count,
            )
        metadata["ooo_applied"] = True
        return capped, metadata

    @staticmethod
    def _effective_project(tracker: TimeTracker):
        task = tracker.task
        if task.parent_version_id and task.parent_version:
            return task.parent_version.project
        if task.parent_id and task.parent:
            return task.parent.project
        return task.project

    def _empty_time_state(self) -> dict[str, Any]:
        return {
            "billable": ZERO,
            "non_billable": ZERO,
            "by_month": defaultdict(lambda: {"billable": ZERO, "non_billable": ZERO}),
            "project_hours": defaultdict(Decimal),
            "client_hours": defaultdict(Decimal),
            "daily_hours": defaultdict(Decimal),
        }

    def _load_time(
        self,
        members: list[User],
    ) -> tuple[
        dict[int, dict[str, Any]],
        dict[int, dict[int, Decimal]],
        dict[int, dict[int, Decimal]],
    ]:
        states = {member.id: self._empty_time_state() for member in members}
        contributor_ids = list(
            User.objects.exclude(role__in=EXTERNAL_ROLES)
            .exclude(role="")
            .values_list("id", flat=True)
        )
        project_people: dict[int, dict[int, Decimal]] = defaultdict(
            lambda: defaultdict(Decimal)
        )
        client_people: dict[int, dict[int, Decimal]] = defaultdict(
            lambda: defaultdict(Decimal)
        )
        now = timezone.now()
        local_today = timezone.localdate(now)
        period_filter = Q(date__gte=self.date_from, date__lte=self.date_to)
        if self.date_from <= local_today <= self.date_to:
            # TimeTracker.start currently records a UTC date. Include live timers
            # so an evening Chicago timer is not lost after UTC midnight.
            period_filter |= Q(is_active=True)
        trackers = (
            TimeTracker.objects.filter(user_id__in=contributor_ids)
            .filter(period_filter)
            .select_related(
                "task__project",
                "task__parent__project",
                "task__parent_version__project",
            )
            .order_by("id")
        )
        negative_count = 0
        live_timer_issues: dict[str, int] = defaultdict(int)
        for tracker in trackers:
            report_date = tracker_report_date(tracker, local_today)
            if report_date < self.date_from or report_date > self.date_to:
                continue
            hours, live_timer_issue = tracker_hours(
                tracker,
                now,
                local_today,
                report_date,
            )
            if live_timer_issue:
                live_timer_issues[live_timer_issue] += 1
            if hours < ZERO:
                negative_count += 1
                hours = ZERO
            state = states.get(tracker.user_id)
            if state is not None:
                state["daily_hours"][report_date] += hours
            month_key = month_start(report_date)
            project = self._effective_project(tracker)
            if project is not None and project.client_id is not None:
                if state is not None:
                    state["billable"] += hours
                    state["by_month"][month_key]["billable"] += hours
                    state["project_hours"][project.id] += hours
                    state["client_hours"][project.client_id] += hours
                project_people[project.id][tracker.user_id] += hours
                client_people[project.client_id][tracker.user_id] += hours
            elif state is not None:
                state["non_billable"] += hours
                state["by_month"][month_key]["non_billable"] += hours

        if negative_count:
            self._warn(
                "negative_time_ignored",
                f"{negative_count} negative time tracker record(s) were treated as zero.",
                count=negative_count,
            )
        if live_timer_issues["stale"]:
            self._warn(
                "stale_active_timer_excluded",
                "Live elapsed time was excluded from active timer(s) not dated today; stored duration remains included.",
                count=live_timer_issues["stale"],
            )
        if live_timer_issues["missing_start"]:
            self._warn(
                "active_timer_missing_start",
                "Active timer record(s) without a start timestamp contributed stored duration only.",
                count=live_timer_issues["missing_start"],
            )
        excessive_days = sum(
            1
            for state in states.values()
            for hours in state["daily_hours"].values()
            if hours > Decimal("24")
        )
        if excessive_days:
            self._warn(
                "tracked_time_over_24_hours",
                f"Tracked time exceeds 24 hours on {excessive_days} user-day(s); possible duplicate or overlapping entries.",
                count=excessive_days,
            )
        return states, project_people, client_people

    def _allocate_revenue(
        self,
        member_ids: Iterable[int],
        project_people: dict[int, dict[int, Decimal]],
        client_people: dict[int, dict[int, Decimal]],
    ) -> tuple[dict[int, Decimal], dict[str, Decimal]]:
        revenue_by_person = {member_id: ZERO for member_id in member_ids}
        profitability_service = ClientProfitabilityReportService(
            date_from=self.date_from,
            date_to=self.date_to,
        )
        profitability = profitability_service.build_revenue_only()
        normalized_client_people: dict[int, dict[int, Decimal]] = defaultdict(
            lambda: defaultdict(Decimal)
        )
        for raw_client_id, people in client_people.items():
            normalized_client_id = profitability_service.normalized_client_id(
                raw_client_id
            )
            if normalized_client_id is None:
                continue
            for person_id, hours in people.items():
                normalized_client_people[normalized_client_id][person_id] += hours

        for warning in profitability.warnings:
            self._warn(
                f"profitability_{warning['code']}",
                warning["message"],
                count=warning.get("count"),
            )

        source_revenue = ZERO
        attributed_revenue = ZERO
        excluded_contributor_revenue = ZERO
        unallocated_revenue = ZERO
        unallocated_rows = 0
        for client_row in profitability.rows:
            client_id = client_row["client_id"]
            for project_row in profitability.projects_by_client.get(client_id, []):
                revenue = rounded(project_row.get("revenue"))
                if revenue == ZERO:
                    continue
                source_revenue += revenue
                project_id = project_row.get("project_id")
                weights = (
                    project_people.get(project_id, {})
                    if project_id is not None
                    else normalized_client_people.get(client_id, {})
                )
                positive_weights = [
                    (person_id, hours)
                    for person_id, hours in weights.items()
                    if hours > ZERO
                ]
                if not positive_weights:
                    unallocated_revenue += revenue
                    unallocated_rows += 1
                    continue
                for person_id, amount in allocate_revenue_by_hours(
                    revenue, positive_weights
                ):
                    if person_id in revenue_by_person:
                        revenue_by_person[person_id] += amount
                        attributed_revenue += amount
                    else:
                        excluded_contributor_revenue += amount

        if unallocated_rows:
            self._warn(
                "revenue_without_billable_time",
                "Some issued invoice revenue could not be attributed because no billable time was tracked for its project/client in this period.",
                count=unallocated_rows,
                amount=rounded(unallocated_revenue),
            )
        if excluded_contributor_revenue:
            self._warn(
                "revenue_attributed_to_excluded_contributors",
                "Some revenue belongs to inactive or otherwise excluded internal contributors and is not shown on active member rows.",
                amount=rounded(excluded_contributor_revenue),
            )
        return (
            {key: rounded(value) for key, value in revenue_by_person.items()},
            {
                "source_revenue": rounded(source_revenue),
                "attributed_revenue": rounded(attributed_revenue),
                "excluded_contributor_revenue": rounded(excluded_contributor_revenue),
                "unallocated_revenue": rounded(unallocated_revenue),
            },
        )

    @staticmethod
    def _ooo_total(
        ooo_by_day: dict[tuple[int, date], Decimal],
        user_id: int,
        date_from: date,
        date_to: date,
    ) -> Decimal:
        return rounded(
            sum(
                (
                    hours
                    for (record_user_id, record_date), hours in ooo_by_day.items()
                    if record_user_id == user_id and date_from <= record_date <= date_to
                ),
                ZERO,
            )
        )

    def _availability_for(
        self,
        ooo_by_day: dict[tuple[int, date], Decimal],
        user_id: int,
        date_from: date,
        date_to: date,
    ) -> tuple[Decimal, Decimal]:
        base = Decimal(weekday_count(date_from, date_to)) * DEFAULT_DAILY_HOURS
        ooo = self._ooo_total(ooo_by_day, user_id, date_from, date_to)
        return rounded(max(base - ooo, ZERO)), ooo

    @staticmethod
    def _trend_direction(points: list[dict[str, Any]]) -> str:
        rates = [
            point["utilization_rate"]
            for point in points
            if point["utilization_rate"] is not None
        ]
        if len(rates) < 2:
            return "insufficient_data"
        delta = rates[-1] - rates[0]
        if delta >= Decimal("5"):
            return "improving"
        if delta <= Decimal("-5"):
            return "declining"
        return "stable"

    @staticmethod
    def _trend_health(points: list[dict[str, Any]], *, leadership: bool = False) -> str:
        if leadership:
            return "not_applicable"
        rates = [
            point["utilization_rate"]
            for point in points
            if point["utilization_rate"] is not None
        ]
        if not rates:
            return "not_applicable"
        return "healthy" if rates[-1] >= TARGET_UTILIZATION_RATE else "needs_attention"

    @staticmethod
    def _trend_summary(
        name: str, points: list[dict[str, Any]], direction: str, health: str
    ) -> str:
        values = [
            f"{point['label']}: {point['utilization_rate']}%"
            for point in points
            if point["utilization_rate"] is not None
        ]
        if not values:
            return f"{name}: no available working hours in the selected period."
        suffix = direction.replace("_", " ")
        if health != "not_applicable":
            suffix = f"{suffix} and {health.replace('_', ' ')}"
        return f"{name}: {', '.join(values)} — {suffix}."

    def _member_row(
        self,
        member: User,
        state: dict[str, Any],
        ooo_by_day: dict[tuple[int, date], Decimal],
        revenue: Decimal,
        ranges: list[tuple[date, date]],
    ) -> dict[str, Any]:
        leadership = is_leadership_member(member)
        category = "leadership" if leadership else "team"
        available, ooo = self._availability_for(
            ooo_by_day, member.id, self.date_from, self.date_to
        )
        raw_billable = state["billable"]
        raw_non_billable = state["non_billable"]
        billable = rounded(raw_billable)
        non_billable = rounded(raw_non_billable)
        total_tracked = rounded(raw_billable + raw_non_billable)
        utilization = safe_rate(raw_billable, available)
        status, band = status_for_rate(utilization, leadership=leadership)
        monthly_trend = []
        for range_start, range_end in ranges:
            key = month_start(range_start)
            month_time = state["by_month"].get(
                key, {"billable": ZERO, "non_billable": ZERO}
            )
            month_available, month_ooo = self._availability_for(
                ooo_by_day, member.id, range_start, range_end
            )
            raw_month_billable = month_time["billable"]
            raw_month_non_billable = month_time["non_billable"]
            month_billable = rounded(raw_month_billable)
            month_non_billable = rounded(raw_month_non_billable)
            month_rate = safe_rate(raw_month_billable, month_available)
            month_status, month_band = status_for_rate(
                month_rate, leadership=leadership
            )
            monthly_trend.append(
                {
                    "month": key.strftime("%Y-%m"),
                    "label": key.strftime("%B %Y"),
                    "date_from": range_start,
                    "date_to": range_end,
                    "available_hours": month_available,
                    "ooo_hours": month_ooo,
                    "billable_hours": month_billable,
                    "non_billable_hours": month_non_billable,
                    "untracked_hours": rounded(
                        max(
                            month_available
                            - raw_month_billable
                            - raw_month_non_billable,
                            ZERO,
                        )
                    ),
                    "utilization_rate": month_rate,
                    "weighted_utilization_rate": month_rate,
                    "status": month_status,
                    "status_label": STATUS_LABELS[month_status],
                    "status_band": month_band,
                    "is_partial_month": is_partial_month(range_start, range_end),
                }
            )
        trend_direction = self._trend_direction(monthly_trend)
        trend_health = self._trend_health(monthly_trend, leadership=leadership)
        return {
            "user_id": member.id,
            "name": member.name,
            "email": member.email,
            "role": member.role,
            "role_label": member.get_role_display(),
            "dashboard_role": member.dashboard_role or "",
            "category": category,
            "included_in_team_average": not leadership,
            "available_hours": available,
            "ooo_hours": ooo,
            "billable_hours": billable,
            "non_billable_hours": non_billable,
            "total_tracked_hours": total_tracked,
            "untracked_hours": rounded(
                max(available - raw_billable - raw_non_billable, ZERO)
            ),
            "utilization_rate": utilization,
            "weighted_utilization_rate": utilization,
            "status": status,
            "status_label": STATUS_LABELS[status],
            "status_band": band,
            "is_overloaded": utilization is not None and utilization > OVERLOADED_RATE,
            "total_revenue": revenue,
            "revenue_per_hour": (
                None if raw_billable <= ZERO else rounded(revenue / raw_billable)
            ),
            "trend_direction": trend_direction,
            "trend_health": trend_health,
            "trend_summary": self._trend_summary(
                member.name, monthly_trend, trend_direction, trend_health
            ),
            "monthly_trend": monthly_trend,
        }

    def _summary(
        self,
        rows: list[dict[str, Any]],
        ranges: list[tuple[date, date]],
        *,
        category: str,
    ) -> dict[str, Any]:
        available = rounded(sum((row["available_hours"] for row in rows), ZERO))
        ooo = rounded(sum((row["ooo_hours"] for row in rows), ZERO))
        billable = rounded(sum((row["billable_hours"] for row in rows), ZERO))
        non_billable = rounded(sum((row["non_billable_hours"] for row in rows), ZERO))
        tracked = rounded(billable + non_billable)
        revenue = rounded(sum((row["total_revenue"] for row in rows), ZERO))
        weighted_utilization = safe_rate(billable, available)
        utilization = average_rate(row["utilization_rate"] for row in rows)
        is_leadership = category == "leadership"
        summary_status, band = status_for_rate(
            utilization, leadership=is_leadership and bool(rows)
        )
        monthly_trend = []
        for index, (range_start, range_end) in enumerate(ranges):
            points = [row["monthly_trend"][index] for row in rows]
            month_available = rounded(
                sum((point["available_hours"] for point in points), ZERO)
            )
            month_billable = rounded(
                sum((point["billable_hours"] for point in points), ZERO)
            )
            month_non_billable = rounded(
                sum((point["non_billable_hours"] for point in points), ZERO)
            )
            month_ooo = rounded(sum((point["ooo_hours"] for point in points), ZERO))
            month_weighted_rate = safe_rate(month_billable, month_available)
            month_rate = average_rate(point["utilization_rate"] for point in points)
            point_status, point_band = status_for_rate(
                month_rate, leadership=is_leadership and bool(rows)
            )
            monthly_trend.append(
                {
                    "month": month_start(range_start).strftime("%Y-%m"),
                    "label": month_start(range_start).strftime("%B %Y"),
                    "date_from": range_start,
                    "date_to": range_end,
                    "available_hours": month_available,
                    "ooo_hours": month_ooo,
                    "billable_hours": month_billable,
                    "non_billable_hours": month_non_billable,
                    "untracked_hours": rounded(
                        max(
                            month_available - month_billable - month_non_billable,
                            ZERO,
                        )
                    ),
                    "utilization_rate": month_rate,
                    "weighted_utilization_rate": month_weighted_rate,
                    "status": point_status,
                    "status_label": STATUS_LABELS[point_status],
                    "status_band": point_band,
                    "is_partial_month": is_partial_month(range_start, range_end),
                }
            )
        direction = self._trend_direction(monthly_trend)
        health = self._trend_health(
            monthly_trend, leadership=is_leadership and bool(rows)
        )
        name = "Leadership" if is_leadership else "Team average"
        return {
            "category": category,
            "calculation": "arithmetic mean of member utilization rates",
            "member_count": len(rows),
            "available_hours": available,
            "ooo_hours": ooo,
            "billable_hours": billable,
            "non_billable_hours": non_billable,
            "total_tracked_hours": tracked,
            "untracked_hours": rounded(max(available - tracked, ZERO)),
            "utilization_rate": utilization,
            "weighted_utilization_rate": weighted_utilization,
            "status": summary_status,
            "status_label": STATUS_LABELS[summary_status],
            "status_band": band,
            "total_revenue": revenue,
            "revenue_per_hour": (
                None if billable <= ZERO else rounded(revenue / billable)
            ),
            "trend_direction": direction,
            "trend_health": health,
            "trend_summary": self._trend_summary(
                name, monthly_trend, direction, health
            ),
            "monthly_trend": monthly_trend,
        }

    def build(self) -> TeamUtilizationReportResult:
        members = self._load_members()
        member_ids = [member.id for member in members]
        ooo_by_day, ooo_metadata = self._load_ooo_hours(member_ids)
        states, project_people, client_people = self._load_time(members)
        revenue_by_person, revenue_reconciliation = self._allocate_revenue(
            member_ids, project_people, client_people
        )
        ranges = month_ranges(self.date_from, self.date_to)
        rows = [
            self._member_row(
                member,
                states[member.id],
                ooo_by_day,
                revenue_by_person[member.id],
                ranges,
            )
            for member in members
        ]
        rows.sort(
            key=lambda row: (
                not row["included_in_team_average"],
                row["name"].lower(),
                row["user_id"],
            )
        )
        team_rows = [row for row in rows if row["included_in_team_average"]]
        leadership_rows = [row for row in rows if not row["included_in_team_average"]]
        return TeamUtilizationReportResult(
            period={
                "selection": self.period_selection,
                "label": self.period_label,
                "date_from": self.date_from,
                "date_to": self.date_to,
                "inclusive": True,
            },
            target={
                "utilization_rate": TARGET_UTILIZATION_RATE,
                "significantly_below_rate": SIGNIFICANTLY_BELOW_RATE,
                "overloaded_rate": OVERLOADED_RATE,
            },
            availability={
                "calculation": "8 hours per Monday-Friday weekday minus OOO",
                "daily_hours": DEFAULT_DAILY_HOURS,
                "weekly_hours": DEFAULT_WEEKLY_HOURS,
                **ooo_metadata,
            },
            revenue_attribution={
                "basis": "issued invoice total on invoice bill date",
                "statuses": ["approved", "sent", "paid", "deposited"],
                "method": "project revenue prorated by each person's billable tracked hours in the period",
                "zero_billable_behavior": "revenue_per_hour is null",
                "currency_code": "USD",
                "currency_symbol": "$",
                **revenue_reconciliation,
            },
            team_average=self._summary(team_rows, ranges, category="team"),
            leadership_summary=self._summary(
                leadership_rows, ranges, category="leadership"
            ),
            results=rows,
            warnings=self.warnings,
        )
