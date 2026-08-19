"""Merch sales and restock report: store rows with nested products."""

from __future__ import annotations

from calendar import monthrange
from datetime import date
from decimal import Decimal
from itertools import groupby
from typing import Any

from django.db.models import F, Sum
from django.utils import timezone

from client.models import RestockSuggestion
from user.constants import UserRoleChoices

ZERO = Decimal("0.000")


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

    qs = qs.explode_items().filter(item_product_id__isnull=False)
    if product_ids:
        qs = qs.filter(item_product_id__in=product_ids)

    product_totals = (
        qs.order_by()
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

    results = []
    for client_id, group in groupby(product_totals, key=lambda row: row["client_id"]):
        rows = list(group)
        first = rows[0]
        results.append(
            {
                "client_id": first["client_id"],
                "store_name": first["store_name"],
                "store_email": first["store_email"],
                "company_id": first["company_id"],
                "products": [
                    {
                        "product_id": row["product_id"],
                        "product_name": row["product_name"] or "",
                        "total_quantity_sold": row["total_quantity_sold"] or ZERO,
                        "total_quantity_suggested": row["total_quantity_suggested"]
                        or ZERO,
                    }
                    for row in rows
                ],
            }
        )

    resolved = period or {
        "selection": "monthly",
        "label": date_from.strftime("%B %Y"),
        "year": date_from.year,
        "month": date_from.month,
        "quarter": None,
        "date_from": date_from,
        "date_to": date_to,
    }
    return {
        "period": resolved,
        "available_periods": available_merch_periods(today),
        "results": results,
    }
