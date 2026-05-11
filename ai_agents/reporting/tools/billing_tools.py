"""
ORM reporting tools — billing domain.

User identity is read from the acting-user contextvar set by the orchestrator
engine before each tool call. Tools never ask the LLM for user_id or role.

Bill model notes:
  - Client FK is `client` (not `user`)
  - No paid_amount column — paid total comes from payments__amount (InvoicePayment)
  - Status choices: draft, approved, sent, paid, deposited, cancelled
  - Outstanding (AR aging) = approved or sent (billed but not yet paid)
"""
import logging
from typing import Any, Type

from asgiref.sync import sync_to_async
from django.db.models import Sum, Count, F, Q, ExpressionWrapper, DecimalField
from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from ai_agents.tools._scope import get_acting_user
from ..pipeline.period_utils import parse_period

logger = logging.getLogger(__name__)

# Roles that see ALL data unscoped (no client_id filter applied)
_ADMIN_ROLES = {"super_admin", "admin", "owner", "manager_project"}


def _get_user_context() -> tuple[int | None, str]:
    """Return (user_id, user_role) from the acting-user contextvar."""
    user = get_acting_user()
    if user is None:
        return None, "owner"  # unscoped fallback (e.g. pipeline direct call)
    return user.id, str(getattr(user, "role", "owner"))


# ── Input schemas — period only, no user_id/role exposed to LLM ──────────────

class PeriodInput(BaseModel):
    period: str = Field(
        default="this month",
        description="Time period to report on. Examples: 'this month', 'last quarter', 'this year', 'last 30 days'. Defaults to this month.",
    )


class EmptyInput(BaseModel):
    pass


# ── Scope helpers ─────────────────────────────────────────────────────────────

def _scope_bills(qs, user_id, user_role):
    """Restrict queryset to bills visible to user_id (non-admin roles see only their own)."""
    if user_role in _ADMIN_ROLES or user_id is None:
        return qs
    return qs.filter(Q(created_by_id=user_id) | Q(client_id=user_id))


# ── Tools ─────────────────────────────────────────────────────────────────────

class GetClientBillingTool(BaseTool):
    name: str = "get_client_billing"
    description: str = (
        "Returns total invoiced amount and amount paid per client for a given period. "
        "Use for revenue summaries, client billing overviews, and payment status reports."
    )
    args_schema: Type[BaseModel] = PeriodInput

    def _run(self, period: str = "this month") -> dict[str, Any]:
        from billing.models import Invoice
        user_id, user_role = _get_user_context()
        start, end = parse_period(period)
        logger.debug("[get_client_billing] user_id=%s role=%r period=%r→%s to %s", user_id, user_role, period, start, end)

        qs = Invoice.objects.filter(bill_date__range=(start, end))
        qs = _scope_bills(qs, user_id, user_role)
        rows = (
            qs
            .values(client_name=F("client__email"))
            .annotate(
                total_invoiced=Sum("total_amount"),
                total_paid=Sum("payments__amount"),
                invoice_count=Count("id"),
            )
            .order_by("-total_invoiced")[:50]
        )
        result = list(rows)
        logger.info("[get_client_billing] OK | rows=%d period=%s to %s", len(result), start, end)
        return {"period": f"{start} to {end}", "rows": result, "row_count": len(result)}

    async def _arun(self, period: str = "this month") -> dict[str, Any]:
        return await sync_to_async(self._run)(period)


class GetARAgingTool(BaseTool):
    name: str = "get_ar_aging"
    description: str = (
        "Returns outstanding (unpaid) invoices grouped by age bucket (0-30, 31-60, 61-90, 90+ days). "
        "Use for accounts-receivable aging reports and overdue invoice analysis."
    )
    args_schema: Type[BaseModel] = EmptyInput

    def _run(self) -> dict[str, Any]:
        from billing.models import Invoice
        from django.utils import timezone

        user_id, user_role = _get_user_context()
        today = timezone.localdate()
        # approved = billed but awaiting payment; sent = sent to client but not yet paid
        qs = Invoice.objects.filter(status__in=["approved", "sent"])
        qs = _scope_bills(qs, user_id, user_role)

        logger.debug("[get_ar_aging] user_id=%s role=%r checking outstanding invoices", user_id, user_role)

        buckets: dict[str, list] = {"0-30": [], "31-60": [], "61-90": [], "90+": []}
        for bill in qs.values("id", "total_amount", "bill_date", "client__email"):
            # bill_date is DateField — already a datetime.date, no .date() needed
            age = (today - bill["bill_date"]).days if bill["bill_date"] else 0
            outstanding = float(bill["total_amount"] or 0)
            record = {
                "bill_id": bill["id"],
                "client": bill["client__email"],
                "outstanding": outstanding,
                "age_days": age,
            }
            if age <= 30:
                buckets["0-30"].append(record)
            elif age <= 60:
                buckets["31-60"].append(record)
            elif age <= 90:
                buckets["61-90"].append(record)
            else:
                buckets["90+"].append(record)

        total = sum(len(v) for v in buckets.values())
        logger.info("[get_ar_aging] OK | total_outstanding=%d", total)
        return {"as_of": str(today), "buckets": {k: v[:20] for k, v in buckets.items()}}

    async def _arun(self) -> dict[str, Any]:
        return await sync_to_async(self._run)()


class GetMarginSummaryTool(BaseTool):
    name: str = "get_margin_summary"
    description: str = (
        "Returns revenue, cost, gross profit, and margin % per client order for a period. "
        "Use for profitability analysis, margin reports, and P&L summaries."
    )
    args_schema: Type[BaseModel] = PeriodInput

    def _run(self, period: str = "this month") -> dict[str, Any]:
        from billing.models import InvoiceCOLine
        user_id, user_role = _get_user_context()
        start, end = parse_period(period)
        logger.debug("[get_margin_summary] user_id=%s role=%r period=%s to %s", user_id, user_role, start, end)

        qs = InvoiceCOLine.objects.filter(invoice__bill_date__range=(start, end))
        if user_role not in _ADMIN_ROLES and user_id is not None:
            qs = qs.filter(
                Q(invoice__created_by_id=user_id) | Q(invoice__client_id=user_id)
            )
        rows = (
            qs
            .values(
                order_id=F("customer_order__id"),
                client=F("customer_order__client__email"),
            )
            .annotate(
                revenue=Sum("amount"),
                cost=Sum(ExpressionWrapper(
                    F("unit_cost") * F("quantity"),
                    output_field=DecimalField(),
                )),
            )
            .order_by("-revenue")[:50]
        )
        result = []
        for r in rows:
            rev = float(r["revenue"] or 0)
            cost = float(r["cost"] or 0)
            profit = rev - cost
            margin = round(profit / rev * 100, 1) if rev else 0
            result.append({
                "order_id": r["order_id"],
                "client": r["client"],
                "revenue": rev,
                "cost": cost,
                "gross_profit": profit,
                "margin_pct": margin,
            })
        logger.info("[get_margin_summary] OK | rows=%d period=%s to %s", len(result), start, end)
        return {"period": f"{start} to {end}", "rows": result}

    async def _arun(self, period: str = "this month") -> dict[str, Any]:
        return await sync_to_async(self._run)(period)
