"""
Design / Development proposal pricing.

No unit × quantity math — design/dev engagements are priced per phase with
flat fees, plus an optional fee schedule (milestone percentages that must
sum to 100). Models the MSHB New Brand Development format:

    Phase 1: Naming & Brand Positioning Sprint — $25,000
    Phase 2: Brand Identity System             — $35,000
    Phase 3: Core Brand Assets                 — $20,000
    Phase 4: Website Design & Development      — $30,000
    Total Investment: $110,000

    Fee Schedule:
      [40%] Billed upon project kickoff
      [30%] Billed upon name/design direction approval
      [30%] Billed upon delivery of final toolkit & website launch
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Any


_THREE_PLACES = Decimal("0.001")


def _as_decimal(value: Any) -> Decimal:
    if value is None or value == "":
        return Decimal("0")
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def _quantize(value: Decimal) -> Decimal:
    return value.quantize(_THREE_PLACES, rounding=ROUND_HALF_UP)


def price_design_dev(
    phases: list[dict],
    fee_schedule_percents: list[dict] | None = None,
    hourly_rate: Decimal | float | str | None = None,
) -> dict:
    """
    Price a design/dev engagement.

    `phases` = ``[{"name": "Naming & Positioning", "description": "...",
                   "includes": [...], "deliverable": "...", "fee": 25000}, ...]``

    `fee_schedule_percents` = ``[{"milestone": "Project kickoff", "percent": 40},
                                 {"milestone": "Name approval", "percent": 30},
                                 {"milestone": "Final delivery", "percent": 30}]``
    Percents must sum to 100 exactly (Decimal compare).

    `hourly_rate` — blended rate for out-of-scope hours, e.g. 200 ($200/hr).

    Returns a dict with `phases`, `fee_schedule`, `total`, `hourly_rate` —
    shaped to slot directly into ProposalVersion fields of the same name.
    """
    if not phases:
        raise ValueError("design_dev pricing requires at least one phase")

    priced_phases: list[dict] = []
    total = Decimal("0")
    for phase in phases:
        fee = _quantize(_as_decimal(phase.get("fee", 0)))
        priced_phases.append(
            {
                "name": phase.get("name", ""),
                "description": phase.get("description", ""),
                "includes": list(phase.get("includes") or []),
                "deliverable": phase.get("deliverable", ""),
                "fee": str(fee),
            }
        )
        total += fee

    total = _quantize(total)

    # Fee schedule — percentages → amounts. Raise if they don't sum to 100.
    fee_schedule: list[dict] = []
    if fee_schedule_percents:
        percent_sum = sum(
            (_as_decimal(m.get("percent", 0)) for m in fee_schedule_percents),
            Decimal("0"),
        )
        if percent_sum != Decimal("100"):
            raise ValueError(
                f"fee_schedule_percents must sum to 100 (got {percent_sum})"
            )
        for milestone in fee_schedule_percents:
            percent = _as_decimal(milestone.get("percent", 0))
            amount = _quantize(total * percent / Decimal("100"))
            fee_schedule.append(
                {
                    "milestone": milestone.get("milestone", ""),
                    "percent": str(percent),
                    "amount": str(amount),
                }
            )

    return {
        "phases": priced_phases,
        "fee_schedule": fee_schedule,
        "total": str(total),
        "hourly_rate": str(_as_decimal(hourly_rate)) if hourly_rate else "0",
    }
