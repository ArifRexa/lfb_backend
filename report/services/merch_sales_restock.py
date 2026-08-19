"""Merch sales and restock report: store rows with nested products."""

from __future__ import annotations

from calendar import monthrange
from datetime import date
from decimal import Decimal
from itertools import groupby
from typing import Any

from django.db.models import Count, F, Sum
from django.utils import timezone

from client.constants import RestockSuggestionStatusChoices
from client.models import RestockSuggestion
from client.services.restock_suggestion import format_restock_week_label
from user.constants import UserRoleChoices

ZERO = Decimal("0.000")
APPROVED_STATUSES = (
    RestockSuggestionStatusChoices.CLIENT_APPROVED,
    RestockSuggestionStatusChoices.APPROVED,
)


def _shift_month(year: int, month: int, delta: int) -> tuple[int, int]:
    index = year * 12 + (month - 1) + delta
    return index // 12, index % 12 + 1


def rolling_month_window(today: date) -> list[tuple[int, int]]:
    """Current calendar month plus the previous 12 (13 months)."""
    return [_shift_month(today.year, today.month, delta) for delta in range(-12, 1)]


def contained_quarters(months: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Quarters whose three months all sit in the rolling window."""
    month_set = set(months)
    quarters: list[tuple[int, int]] = []
    seen: set[tuple[int, int]] = set()
    for year, month in months:
        quarter = ((month - 1) // 3) + 1
        first = ((quarter - 1) * 3) + 1
        q_months = [(year, first), (year, first + 1), (year, first + 2)]
        key = (year, quarter)
        if key not in seen and all(item in month_set for item in q_months):
            seen.add(key)
            quarters.append(key)
    return quarters


def month_bounds(year: int, month: int) -> tuple[date, date]:
    return date(year, month, 1), date(year, month, monthrange(year, month)[1])


def quarter_bounds(year: int, quarter: int) -> tuple[date, date]:
    first_month = ((quarter - 1) * 3) + 1
    last_month = first_month + 2
    return (
        date(year, first_month, 1),
        date(year, last_month, monthrange(year, last_month)[1]),
    )


def window_label(months: list[tuple[int, int]]) -> str:
    first = date(months[0][0], months[0][1], 1).strftime("%B %Y")
    last = date(months[-1][0], months[-1][1], 1).strftime("%B %Y")
    return f"{first}–{last}"


def available_merch_periods(today: date | None = None) -> dict[str, list[dict[str, Any]]]:
    today = today or timezone.localdate()
    months = rolling_month_window(today)
    quarters = contained_quarters(months)
    month_options = []
    for year, month in months:
        date_from, date_to = month_bounds(year, month)
        month_options.append(
            {
                "period": "monthly",
                "year": year,
                "month": month,
                "label": date(year, month, 1).strftime("%B %Y"),
                "date_from": date_from,
                "date_to": date_to,
            }
        )
    quarter_options = []
    for year, quarter in quarters:
        date_from, date_to = quarter_bounds(year, quarter)
        quarter_options.append(
            {
                "period": "quarterly",
                "year": year,
                "quarter": quarter,
                "label": f"Q{quarter} {year}",
                "date_from": date_from,
                "date_to": date_to,
            }
        )
    return {"months": month_options, "quarters": quarter_options}


class MerchPeriodError(ValueError):
    """Raised when the requested period is outside the rolling window."""


def resolve_merch_period(
    *,
    period: str | None = None,
    year: int | None = None,
    month: int | None = None,
    quarter: int | None = None,
    today: date | None = None,
) -> dict[str, Any]:
    today = today or timezone.localdate()
    months = rolling_month_window(today)
    quarters = contained_quarters(months)
    month_set = set(months)
    quarter_set = set(quarters)
    allowed = window_label(months)

    if period is None:
        period = "quarterly" if quarter is not None else "monthly"

    if period == "monthly":
        if quarter is not None:
            raise MerchPeriodError("quarter can only be used with period=quarterly.")
        year = today.year if year is None else year
        month = today.month if month is None else month
        if (year, month) not in month_set:
            raise MerchPeriodError(
                f"{date(year, month, 1).strftime('%B %Y')} is outside the "
                f"allowed window ({allowed})."
            )
        date_from, date_to = month_bounds(year, month)
        return {
            "selection": "monthly",
            "label": date(year, month, 1).strftime("%B %Y"),
            "year": year,
            "month": month,
            "quarter": None,
            "date_from": date_from,
            "date_to": date_to,
        }

    if period == "quarterly":
        if month is not None:
            raise MerchPeriodError("month can only be used with period=monthly.")
        if year is None or quarter is None:
            raise MerchPeriodError("period=quarterly requires year and quarter.")
        if (year, quarter) not in quarter_set:
            raise MerchPeriodError(
                f"Q{quarter} {year} is outside the allowed window ({allowed})."
            )
        date_from, date_to = quarter_bounds(year, quarter)
        return {
            "selection": "quarterly",
            "label": f"Q{quarter} {year}",
            "year": year,
            "month": None,
            "quarter": quarter,
            "date_from": date_from,
            "date_to": date_to,
        }

    raise MerchPeriodError("period must be monthly or quarterly.")


def week_of_month(value: date) -> int:
    return ((value.day - 1) // 7) + 1


def period_week_spine(date_from: date, date_to: date) -> list[dict[str, Any]]:
    """W1–W4 week-start slots overlapping [date_from, date_to]."""
    slots: list[dict[str, Any]] = []
    year, month = date_from.year, date_from.month
    while True:
        last_day = monthrange(year, month)[1]
        for week in range(1, 5):
            start_day = 1 + (week - 1) * 7
            if start_day > last_day:
                break
            start = date(year, month, start_day)
            end = date(year, month, min(week * 7, last_day))
            if end < date_from or start > date_to:
                continue
            slots.append(
                {
                    "week": week,
                    "date": start,
                    "label": format_restock_week_label(start),
                }
            )
        if (year, month) == (date_to.year, date_to.month):
            break
        if month == 12:
            year, month = year + 1, 1
        else:
            month += 1
    return slots


def _qty(value) -> Decimal:
    return value if value is not None else ZERO


def build_merch_sales_restock_report(
    *,
    company: int,
    date_from: date,
    date_to: date,
    store_ids: list[int] | None = None,
    product_ids: list[int] | None = None,
    period: dict[str, Any] | None = None,
    today: date | None = None,
) -> dict[str, Any]:
    qs = RestockSuggestion.objects.filter(
        client__role=UserRoleChoices.CLIENT,
        client__company_id=company,
        date__gte=date_from,
        date__lte=date_to,
    )
    if store_ids:
        qs = qs.filter(client_id__in=store_ids)

    approved_by_client = {
        row["client_id"]: row["weeks_approved"]
        for row in (
            qs.filter(status__in=APPROVED_STATUSES)
            .order_by()
            .values("client_id")
            .annotate(weeks_approved=Count("id"))
        )
    }

    exploded = qs.explode_items().filter(item_product_id__isnull=False)
    if product_ids:
        exploded = exploded.filter(item_product_id__in=product_ids)

    product_totals = (
        exploded.order_by()
        .values(
            "client_id",
            store_name=F("client__name"),
            store_email=F("client__email"),
            company_id=F("client__company_id"),
            product_id=F("item_product_id"),
            product_name=F("item_product_name"),
        )
        .annotate(
            total_quantity_sold=Sum("item_quantity_sold"),
            total_quantity_suggested=Sum("item_quantity_suggested"),
        )
        .order_by("client_id", "product_id")
    )

    sold_by_week: dict[int, dict[tuple[int, int, int], Decimal]] = {}
    for row in (
        exploded.order_by()
        .values("client_id", "date")
        .annotate(quantity_sold=Sum("item_quantity_sold"))
    ):
        restock_date = row["date"]
        if restock_date is None:
            continue
        key = (restock_date.year, restock_date.month, week_of_month(restock_date))
        client_map = sold_by_week.setdefault(row["client_id"], {})
        client_map[key] = client_map.get(key, ZERO) + _qty(row["quantity_sold"])

    week_spine = period_week_spine(date_from, date_to)

    results = []
    for client_id, group in groupby(product_totals, key=lambda row: row["client_id"]):
        rows = list(group)
        first = rows[0]
        products = [
            {
                "product_id": row["product_id"],
                "product_name": row["product_name"] or "",
                "total_quantity_sold": _qty(row["total_quantity_sold"]),
                "total_quantity_suggested": _qty(row["total_quantity_suggested"]),
            }
            for row in rows
        ]
        units_sold = sum((p["total_quantity_sold"] for p in products), ZERO)
        units_suggested = sum(
            (p["total_quantity_suggested"] for p in products), ZERO
        )
        client_weeks = sold_by_week.get(client_id, {})
        weekly_sold = []
        for slot in week_spine:
            slot_date: date = slot["date"]
            key = (slot_date.year, slot_date.month, slot["week"])
            weekly_sold.append(
                {
                    "week": slot["week"],
                    "label": slot["label"],
                    "date": slot_date,
                    "quantity_sold": client_weeks.get(key, ZERO),
                }
            )
        results.append(
            {
                "client_id": first["client_id"],
                "store_name": first["store_name"],
                "store_email": first["store_email"],
                "company_id": first["company_id"],
                "weekly_sold": weekly_sold,
                "units_sold": units_sold,
                "sales_value": None,
                "units_suggested": units_suggested,
                "units_sent": units_suggested,
                "weeks_approved": approved_by_client.get(client_id, 0),
                "products": products,
            }
        )

    return {
        "results": results,
    }
