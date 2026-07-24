"""
Map a `ProposalVersion` (+ owning `ProjectProposal`) into the Qwilr
`substitutions` payload.

Qwilr tokens are STRINGS ONLY per the docs — numeric and date values must be
pre-formatted here before they leave. Repeating tokens (arrays of objects)
are allowed and used for line items, phases, fee-schedule milestones, and
objectives.

The token names below are the suggested convention — the Qwilr template
author must use the same names. Anything not present in the template is
ignored by Qwilr (tokens are opt-in).

Consumer contract:
    subs = proposal_version_to_substitutions(version, proposal)
    QwilrService.create_page_from_template(
        template_id=template_id,
        name=proposal.title,
        substitutions=subs,
    )
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Iterable

from project.constants import OpportunityTypeChoices


# ---------- formatting helpers ----------


def _fmt_currency(value: Any, *, include_cents: bool = False) -> str:
    if value in (None, "", 0, "0", "0.00"):
        return "$0"
    try:
        dec = Decimal(str(value))
    except (TypeError, ValueError):
        return str(value)
    if include_cents or dec != dec.to_integral_value():
        return f"${dec:,.3f}"
    return f"${int(dec):,}"


def _fmt_percent(value: Any) -> str:
    if value in (None, ""):
        return ""
    try:
        dec = Decimal(str(value))
    except (TypeError, ValueError):
        return str(value)
    if dec == dec.to_integral_value():
        return f"{int(dec)}%"
    return f"{dec}%"


def _fmt_date(value: Any) -> str:
    if not value:
        return ""
    if isinstance(value, (date, datetime)):
        return value.strftime("%B %d, %Y")
    return str(value)


def _join_text(items: Iterable[str], sep: str = "\n") -> str:
    return sep.join(s for s in items if s)


def _as_str(value: Any) -> str:
    if value is None:
        return ""
    return str(value)


# ---------- client context ----------


def _client_substitutions(proposal) -> dict[str, str]:
    client = proposal.effective_client
    if client is None:
        return {
            "client_name": "",
            "client_email": "",
            "client_company": "",
        }
    # User model has `name` + `email`; `company_name` may exist on some users.
    return {
        "client_name": _as_str(getattr(client, "name", "") or ""),
        "client_email": _as_str(getattr(client, "email", "") or ""),
        "client_company": _as_str(getattr(client, "company_name", "") or ""),
    }


# ---------- merchandise mapping ----------


def _extract_merchandise_lines(version) -> tuple[list[dict], dict[str, str]]:
    payload = version.line_items
    if isinstance(payload, dict):
        lines = payload.get("line_items") or []
        totals = {
            "subtotal": _fmt_currency(payload.get("subtotal"), include_cents=True),
            "shipping": _fmt_currency(payload.get("shipping"), include_cents=True),
            "labor": _fmt_currency(payload.get("labor"), include_cents=True),
            "one_time_fees_total": _fmt_currency(
                payload.get("one_time_fees_total"), include_cents=True
            ),
            "total": _fmt_currency(payload.get("total"), include_cents=True),
        }
    elif isinstance(payload, list):
        lines = payload
        totals = {
            "subtotal": "",
            "shipping": "",
            "labor": "",
            "one_time_fees_total": "",
            "total": _fmt_currency(version.est_price, include_cents=True),
        }
    else:
        lines, totals = [], {
            "subtotal": "",
            "shipping": "",
            "labor": "",
            "one_time_fees_total": "",
            "total": _fmt_currency(version.est_price, include_cents=True),
        }
    return lines, totals


def _merchandise_substitutions(version, proposal) -> dict[str, Any]:
    lines, totals = _extract_merchandise_lines(version)
    repeating_lines = [
        {
            "product": _as_str(line.get("product") or line.get("category") or ""),
            "category": _as_str(line.get("category", "")),
            "source": _as_str(line.get("source", "")),
            "quantity": _as_str(line.get("quantity", "")),
            "unit_price": _fmt_currency(line.get("unit_price"), include_cents=True),
            "line_total": _fmt_currency(line.get("line_total"), include_cents=True),
            "formula": _as_str(line.get("formula_display", "")),
        }
        for line in lines
        if isinstance(line, dict)
    ]

    return {
        "intro_letter": _as_str(version.intro_letter),
        "opportunity_summary": _as_str(version.opportunity_summary),
        "approach": _as_str(version.approach),
        "scope_notes": _as_str(version.scope_notes),
        "timeline_summary": _as_str(version.timeline_summary),
        "est_delivery_date": _fmt_date(
            version.est_delivery_date or proposal.est_delivery_date
        ),
        "terms": _as_str(version.terms),
        "line_items": repeating_lines,
        **totals,
    }


# ---------- design / dev mapping ----------


def _design_dev_substitutions(version, proposal) -> dict[str, Any]:
    phases = [
        {
            "name": _as_str(phase.get("name", "")),
            "description": _as_str(phase.get("description", "")),
            "includes_text": _join_text(
                f"• {s}" for s in (phase.get("includes") or []) if s
            ),
            "deliverable": _as_str(phase.get("deliverable", "")),
            "fee": _fmt_currency(phase.get("fee")),
        }
        for phase in (version.phases or [])
        if isinstance(phase, dict)
    ]
    fee_schedule = [
        {
            "milestone": _as_str(milestone.get("milestone", "")),
            "percent": _fmt_percent(milestone.get("percent")),
            "amount": _fmt_currency(milestone.get("amount")),
        }
        for milestone in (version.fee_schedule or [])
        if isinstance(milestone, dict)
    ]
    objectives = [
        {"text": _as_str(obj)} for obj in (version.objectives or []) if obj
    ]

    return {
        "intro_letter": _as_str(version.intro_letter),
        "opportunity_summary": _as_str(version.opportunity_summary),
        "approach": _as_str(version.approach),
        "timeline_summary": _as_str(version.timeline_summary),
        "timeline_weeks": _as_str(version.timeline_weeks or ""),
        "revision_rounds": _as_str(version.revision_rounds or ""),
        "hourly_rate": _fmt_currency(version.hourly_rate),
        "est_delivery_date": _fmt_date(
            version.est_delivery_date or proposal.est_delivery_date
        ),
        "total": _fmt_currency(version.est_price),
        "terms": _as_str(version.terms),
        "objectives": objectives,
        "phases": phases,
        "fee_schedule": fee_schedule,
    }


# ---------- public entry point ----------


_DESIGN_DEV_TYPES = {
    OpportunityTypeChoices.DESIGN,
    OpportunityTypeChoices.BRANDING,
    OpportunityTypeChoices.WEBSITE,
    OpportunityTypeChoices.PRINT,
    OpportunityTypeChoices.PHOTOGRAPHY,
    OpportunityTypeChoices.OTHER,
}


def proposal_version_to_substitutions(version, proposal) -> dict[str, Any]:
    """Build the Qwilr substitutions payload for a ProposalVersion.

    Chooses the merchandise or design/dev mapper based on `proposal.proposal_type`.
    Every value is a string (or a list of dicts whose leaf values are strings)
    so it drops straight into the Qwilr API with no further formatting.
    """
    base: dict[str, Any] = {
        "title": _as_str(proposal.title or version.proposal_title or ""),
        "proposal_number": _as_str(proposal.pk),
        "proposal_version": _as_str(version.version_number),
        "proposal_status": _as_str(proposal.status),
        **_client_substitutions(proposal),
    }

    if proposal.proposal_type == OpportunityTypeChoices.MERCHANDISE:
        base.update(_merchandise_substitutions(version, proposal))
    elif proposal.proposal_type in _DESIGN_DEV_TYPES:
        base.update(_design_dev_substitutions(version, proposal))
    return base
