"""Business logic for the proposal pipeline report."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import Any, Mapping

from django.db.models import (
    Avg,
    Case,
    CharField,
    Count,
    DecimalField,
    DurationField,
    Exists,
    ExpressionWrapper,
    F,
    FloatField,
    IntegerField,
    OuterRef,
    Q,
    QuerySet,
    Sum,
    Value,
    When,
)
from django.db.models.functions import Coalesce, Extract
from django.utils import timezone

from quoting.models import (
    Proposal,
    ProposalStatusChoices,
    ProposalTemplateType,
    QuoteLineItem,
    QuoteServiceLine,
)

ZERO = Decimal("0.000")
MONEY = DecimalField(max_digits=16, decimal_places=3)
STALE_DAYS = 14
STALE_ITEM_LIMIT = 50

WON_STATUSES = (
    ProposalStatusChoices.APPROVED,
    ProposalStatusChoices.CONVERTED,
)
LOST_STATUSES = (ProposalStatusChoices.REJECTED,)
SENT_OR_LATER = (
    ProposalStatusChoices.SENT,
    ProposalStatusChoices.REVISION,
    ProposalStatusChoices.APPROVED,
    ProposalStatusChoices.REJECTED,
    ProposalStatusChoices.EXPIRED,
    ProposalStatusChoices.CONVERTED,
)
APPROVED_OR_LATER = (
    ProposalStatusChoices.APPROVED,
    ProposalStatusChoices.CONVERTED,
)
CLIENT_REVIEWING_STATUSES = (
    ProposalStatusChoices.SENT,
    ProposalStatusChoices.REVISION,
    ProposalStatusChoices.EXPIRED,
)

EXPORT_COLUMNS = [
    "id",
    "display_title",
    "status",
    "effective_client_id",
    "effective_client_name",
    "prepared_by_id",
    "prepared_by_name",
    "value",
    "proposal_type",
    "sent_at",
    "approved_at",
    "rejected_at",
    "quote__converted_at",
    "quote__converted_order_id",
    "created_at",
]
EXPORT_COLUMN_LABELS = {
    "id": "ID",
    "display_title": "Title",
    "status": "Status",
    "effective_client_id": "Client ID",
    "effective_client_name": "Client",
    "prepared_by_id": "Prepared By ID",
    "prepared_by_name": "Prepared By",
    "value": "Value",
    "proposal_type": "Proposal Type",
    "sent_at": "Sent At",
    "approved_at": "Approved At",
    "rejected_at": "Rejected At",
    "quote__converted_at": "Converted At",
    "quote__converted_order_id": "Converted Order ID",
    "created_at": "Created At",
}


def proposal_pipeline_queryset() -> QuerySet[Proposal]:
    """Return proposals with the normalized fields used by the report."""
    has_line = Exists(QuoteLineItem.objects.filter(quote_id=OuterRef("quote_id")))
    has_service = Exists(
        QuoteServiceLine.objects.filter(quote_id=OuterRef("quote_id"))
    )

    return (
        Proposal.objects.select_related(
            "client",
            "quote",
            "quote__client",
            "quote__prepared_by",
        )
        .annotate(
            has_line=has_line,
            has_service=has_service,
            effective_client_id=Coalesce(
                F("client_id"),
                F("quote__client_id"),
                output_field=IntegerField(),
            ),
            effective_client_name=Coalesce(
                F("client__name"),
                F("quote__client__name"),
                Value(""),
                output_field=CharField(max_length=255),
            ),
            prepared_by_id=F("quote__prepared_by_id"),
            prepared_by_name=Coalesce(
                F("quote__prepared_by__name"),
                Value(""),
                output_field=CharField(max_length=255),
            ),
            display_title=Case(
                When(
                    title="",
                    then=Coalesce(
                        F("quote__title"),
                        Value(""),
                        output_field=CharField(max_length=512),
                    ),
                ),
                default=F("title"),
                output_field=CharField(max_length=512),
            ),
            value=Coalesce(
                F("quote__total"),
                Value(ZERO),
                output_field=MONEY,
            ),
            proposal_type=Case(
                When(
                    has_line=True,
                    has_service=True,
                    then=Value(ProposalTemplateType.MIXED),
                ),
                When(has_line=True, then=Value(ProposalTemplateType.MERCHANDISE)),
                default=Value(ProposalTemplateType.SERVICE),
                output_field=CharField(max_length=20),
            ),
        )
    )


def _pct(numerator: int, denominator: int) -> float:
    if not denominator:
        return 0.0
    return round((numerator / denominator) * 100, 2)


def _money(value: Any) -> Decimal:
    if value is None:
        return ZERO
    return Decimal(value).quantize(ZERO)


def _largest_by_count(items: list[dict[str, Any]]) -> dict[str, Any] | None:
    largest = max(items, key=lambda item: item["count"], default=None)
    return largest if largest and largest["count"] > 0 else None


class ProposalPipelineReport:
    """Calculate proposal pipeline metrics for one filtered queryset and period."""

    def __init__(
        self,
        queryset: QuerySet[Proposal],
        params: Mapping[str, Any],
        *,
        now=None,
    ) -> None:
        self.queryset = queryset
        self.params = params
        self.now = now or timezone.now()

    def build(self) -> dict[str, Any]:
        aggregate = self._aggregate()
        return {
            "period": self._period_payload(),
            "metrics": self._metrics_payload(aggregate),
            "funnel": self._funnel_payload(aggregate),
            "stale_proposals": self._stale_payload(),
        }

    def export_queryset(self) -> QuerySet[Proposal]:
        period_activity = (
            self._date_range_q("created_at")
            | self._date_range_q("sent_at")
            | self._date_range_q("approved_at")
            | self._date_range_q("rejected_at")
            | self._date_range_q("quote__converted_at")
        )
        return self.queryset.filter(
            period_activity | Q(status=ProposalStatusChoices.SENT)
        )

    def _date_range_q(self, field: str) -> Q:
        return Q(
            **{
                f"{field}__date__gte": self.params["resolved_date_from"],
                f"{field}__date__lte": self.params["resolved_date_to"],
            }
        )

    def _aggregate(self) -> dict[str, Any]:
        created_period_q = self._date_range_q("created_at")
        sent_period_q = self._date_range_q("sent_at")
        approved_period_q = self._date_range_q("approved_at")
        rejected_period_q = self._date_range_q("rejected_at")
        converted_period_q = self._date_range_q("quote__converted_at")

        converted_without_approval_q = (
            Q(approved_at__isnull=True)
            & Q(status=ProposalStatusChoices.CONVERTED)
            & converted_period_q
        )
        won_period_q = Q(status__in=WON_STATUSES) & (
            approved_period_q | converted_without_approval_q
        )
        lost_period_q = Q(status__in=LOST_STATUSES) & rejected_period_q

        valid_won_close_q = won_period_q & (
            Q(approved_at__gte=F("sent_at"))
            | (
                Q(approved_at__isnull=True)
                & Q(quote__converted_at__gte=F("sent_at"))
            )
        )
        valid_lost_close_q = lost_period_q & Q(rejected_at__gte=F("sent_at"))
        closed_q = Q(sent_at__isnull=False) & (
            valid_won_close_q | valid_lost_close_q
        )
        close_at = Coalesce(
            F("approved_at"),
            F("rejected_at"),
            F("quote__converted_at"),
        )
        close_duration = ExpressionWrapper(
            close_at - F("sent_at"),
            output_field=DurationField(),
        )
        days_to_close = ExpressionWrapper(
            Extract(close_duration, "epoch") / Value(86400.0),
            output_field=FloatField(),
        )

        sent_stage_q = created_period_q & (
            Q(sent_at__isnull=False) | Q(status__in=SENT_OR_LATER)
        )
        approved_stage_q = created_period_q & (
            Q(approved_at__isnull=False) | Q(status__in=APPROVED_OR_LATER)
        )
        converted_stage_q = created_period_q & (
            Q(status=ProposalStatusChoices.CONVERTED)
            | Q(quote__converted_at__isnull=False)
            | Q(quote__converted_order__isnull=False)
        )

        not_sent_q = created_period_q & ~(
            Q(sent_at__isnull=False) | Q(status__in=SENT_OR_LATER)
        )
        client_reviewing_q = sent_stage_q & Q(status__in=CLIENT_REVIEWING_STATUSES)
        rejected_stage_q = sent_stage_q & Q(status=ProposalStatusChoices.REJECTED)
        not_converted_q = approved_stage_q & ~converted_stage_q

        return self.queryset.aggregate(
            draft_count=Count("id", filter=created_period_q),
            period_sent_count=Count("id", filter=sent_period_q),
            sent_count=Count("id", filter=sent_stage_q),
            sent_value=self._sum("value", sent_period_q),
            approved_count=Count("id", filter=approved_stage_q),
            converted_count=Count("id", filter=converted_stage_q),
            won_count=Count("id", filter=won_period_q),
            won_value=self._sum("value", won_period_q),
            lost_count=Count("id", filter=lost_period_q),
            lost_value=self._sum("value", lost_period_q),
            pipeline_value=self._sum(
                "value",
                Q(status=ProposalStatusChoices.SENT),
            ),
            avg_time_to_close_days=Avg(days_to_close, filter=closed_q),
            not_sent_count=Count("id", filter=not_sent_q),
            not_sent_value=self._sum("value", not_sent_q),
            client_reviewing_count=Count("id", filter=client_reviewing_q),
            client_reviewing_value=self._sum("value", client_reviewing_q),
            rejected_stage_count=Count("id", filter=rejected_stage_q),
            rejected_stage_value=self._sum("value", rejected_stage_q),
            not_converted_count=Count("id", filter=not_converted_q),
            not_converted_value=self._sum("value", not_converted_q),
        )

    @staticmethod
    def _sum(field: str, condition: Q):
        return Coalesce(
            Sum(field, filter=condition),
            Value(ZERO),
            output_field=MONEY,
        )

    def _period_payload(self) -> dict[str, Any]:
        return {
            "selection": self.params["resolved_period"],
            "label": self.params["resolved_label"],
            "date_from": self.params["resolved_date_from"],
            "date_to": self.params["resolved_date_to"],
        }

    @staticmethod
    def _dropoff_payload(
        from_stage: str,
        to_stage: str,
        label: str,
        next_count: int,
        previous_count: int,
    ) -> dict[str, Any]:
        count = max(previous_count - next_count, 0)
        return {
            "from_stage": from_stage,
            "to_stage": to_stage,
            "label": label,
            "count": count,
            "percentage": _pct(count, previous_count),
        }

    @staticmethod
    def _loss_payload(
        key: str,
        label: str,
        count: int | None,
        value: Any,
    ) -> dict[str, Any]:
        return {
            "key": key,
            "label": label,
            "count": count or 0,
            "value": _money(value),
        }

    def _metrics_payload(self, aggregate: Mapping[str, Any]) -> dict[str, Any]:
        won_count = aggregate["won_count"] or 0
        lost_count = aggregate["lost_count"] or 0
        won_value = _money(aggregate["won_value"])
        avg_close = aggregate["avg_time_to_close_days"]

        return {
            "proposals_sent_count": aggregate["period_sent_count"] or 0,
            "proposals_sent_value": _money(aggregate["sent_value"]),
            "proposals_won_count": won_count,
            "proposals_won_value": won_value,
            "proposals_lost_count": lost_count,
            "proposals_lost_value": _money(aggregate["lost_value"]),
            "win_rate": _pct(won_count, won_count + lost_count),
            "avg_deal_size": (
                (won_value / won_count).quantize(ZERO) if won_count else ZERO
            ),
            "avg_time_to_close_days": round(float(avg_close or 0), 2),
            "pipeline_value": _money(aggregate["pipeline_value"]),
        }

    def _funnel_payload(self, aggregate: Mapping[str, Any]) -> dict[str, Any]:
        draft_count = aggregate["draft_count"] or 0
        sent_count = aggregate["sent_count"] or 0
        approved_count = aggregate["approved_count"] or 0
        converted_count = aggregate["converted_count"] or 0

        dropoffs = [
            self._dropoff_payload(
                "draft",
                "sent",
                "Drafts not sent",
                sent_count,
                draft_count,
            ),
            self._dropoff_payload(
                "sent",
                "approved",
                "Sent but not approved",
                approved_count,
                sent_count,
            ),
            self._dropoff_payload(
                "approved",
                "converted",
                "Approved but not converted to order",
                converted_count,
                approved_count,
            ),
        ]
        loss_reasons = [
            self._loss_payload(
                "not_sent",
                "Drafts not sent",
                aggregate["not_sent_count"],
                aggregate["not_sent_value"],
            ),
            self._loss_payload(
                "client_reviewing",
                "Sent awaiting client response, revision, or expiry",
                aggregate["client_reviewing_count"],
                aggregate["client_reviewing_value"],
            ),
            self._loss_payload(
                "rejected",
                "Rejected proposals",
                aggregate["rejected_stage_count"],
                aggregate["rejected_stage_value"],
            ),
            self._loss_payload(
                "not_converted",
                "Approved but not converted to order",
                aggregate["not_converted_count"],
                aggregate["not_converted_value"],
            ),
        ]

        return {
            "draft": self._stage_payload(draft_count),
            "sent": self._stage_payload(sent_count, draft_count, dropoffs[0]),
            "approved": self._stage_payload(
                approved_count,
                sent_count,
                dropoffs[1],
            ),
            "converted": self._stage_payload(
                converted_count,
                approved_count,
                dropoffs[2],
            ),
            "dropoffs": dropoffs,
            "biggest_dropoff": _largest_by_count(dropoffs),
            "loss_reasons": loss_reasons,
            "biggest_loss_reason": _largest_by_count(loss_reasons),
        }

    @staticmethod
    def _stage_payload(
        count: int,
        previous_count: int | None = None,
        dropoff: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        if previous_count is None:
            return {
                "count": count,
                "conversion_from_previous_pct": None,
                "dropoff_from_previous_count": None,
                "dropoff_from_previous_pct": None,
            }
        return {
            "count": count,
            "conversion_from_previous_pct": _pct(count, previous_count),
            "dropoff_from_previous_count": dropoff["count"] if dropoff else 0,
            "dropoff_from_previous_pct": dropoff["percentage"] if dropoff else 0.0,
        }

    def _stale_payload(self) -> dict[str, Any]:
        cutoff = self.now - timedelta(days=STALE_DAYS)
        stale_queryset = self.queryset.filter(
            status=ProposalStatusChoices.SENT,
            sent_at__isnull=False,
            sent_at__lte=cutoff,
        ).order_by("sent_at")
        aggregate = stale_queryset.aggregate(
            count=Count("id"),
            total_value=Coalesce(
                Sum("value"),
                Value(ZERO),
                output_field=MONEY,
            ),
        )
        count = aggregate["count"] or 0
        total_value = _money(aggregate["total_value"])

        items = [
            self._stale_item(row)
            for row in stale_queryset.values(
                "id",
                "display_title",
                "effective_client_id",
                "effective_client_name",
                "value",
                "sent_at",
            )[:STALE_ITEM_LIMIT]
        ]
        message = (
            f"{count} proposal{'s' if count != 1 else ''} awaiting response "
            f"for {STALE_DAYS}+ days. Total value: ${total_value:,.2f}. Follow up."
            if count
            else "No stale proposals."
        )
        return {
            "count": count,
            "total_value": total_value,
            "message": message,
            "items": items,
        }

    def _stale_item(self, row: Mapping[str, Any]) -> dict[str, Any]:
        sent_at = row["sent_at"]
        days_waiting = (
            int((self.now - sent_at).total_seconds() / 86400) if sent_at else 0
        )
        return {
            "id": row["id"],
            "title": row["display_title"] or f"Proposal {row['id']}",
            "client_id": row["effective_client_id"],
            "client_name": row["effective_client_name"],
            "value": _money(row["value"]),
            "sent_at": sent_at,
            "days_waiting": days_waiting,
        }
