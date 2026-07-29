"""Proposal pipeline metrics report: sent/won/lost, funnel, stale, Excel export."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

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
    Sum,
    Value,
    When,
)
from django.db.models.functions import Coalesce, Extract
from django.http import HttpResponse
from django.utils import timezone
from rest_framework import decorators, viewsets
from rest_framework.response import Response

from app.utils.views import ExportMixin
from quoting.models import (
    Proposal,
    ProposalStatusChoices,
    ProposalTemplateType,
    QuoteLineItem,
    QuoteServiceLine,
)
from report.filters import ProposalPipelineFilterSet
from report.serializers.proposal_pipeline import (
    ProposalPipelineQuerySerializer,
    ProposalPipelineReportSerializer,
)

ZERO = Decimal("0.000")
MONEY = DecimalField(max_digits=16, decimal_places=3)
STALE_DAYS = 14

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


class ProposalPipelineReportViewSet(viewsets.GenericViewSet, ExportMixin):
    """
    Pipeline metrics for quoting.Proposal.

    Query params:
      period / date_from / date_to / year / month / quarter
      client, prepared_by, proposal_type (merchandise|service|mixed)

    GET  /                 -> summary metrics + funnel + stale
    GET  /export/xlsx/     -> filtered proposal detail rows
    """

    serializer_class = ProposalPipelineReportSerializer
    filterset_class = ProposalPipelineFilterSet
    http_method_names = ["get", "head", "options"]
    pagination_class = None
    queryset = Proposal.objects.none()

    def _parse_query(self, request):
        query = ProposalPipelineQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        return query.validated_data

    def get_queryset(self):
        has_line = Exists(
            QuoteLineItem.objects.filter(quote_id=OuterRef("quote_id"))
        )
        has_service = Exists(
            QuoteServiceLine.objects.filter(quote_id=OuterRef("quote_id"))
        )

        qs = (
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
        return qs

    @staticmethod
    def _pct(numerator: int, denominator: int) -> float:
        if not denominator:
            return 0.0
        return round((numerator / denominator) * 100, 2)

    @staticmethod
    def _money(value) -> Decimal:
        if value is None:
            return ZERO
        return Decimal(value).quantize(ZERO)

    @staticmethod
    def _date_range_q(field: str, params) -> Q:
        return Q(
            **{
                f"{field}__date__gte": params["resolved_date_from"],
                f"{field}__date__lte": params["resolved_date_to"],
            }
        )

    def _loss_payload(self, key, label, count, value) -> dict:
        return {
            "key": key,
            "label": label,
            "count": count or 0,
            "value": self._money(value),
        }

    def _dropoff_payload(self, from_stage, to_stage, label, numerator, denominator):
        count = max((denominator or 0) - (numerator or 0), 0)
        return {
            "from_stage": from_stage,
            "to_stage": to_stage,
            "label": label,
            "count": count,
            "percentage": self._pct(count, denominator or 0),
        }

    def _build_stale(self, qs):
        cutoff = timezone.now() - timedelta(days=STALE_DAYS)
        stale_qs = qs.filter(
            status=ProposalStatusChoices.SENT,
            sent_at__isnull=False,
            sent_at__lte=cutoff,
        ).order_by("sent_at")

        agg = stale_qs.aggregate(
            count=Count("id"),
            total_value=Coalesce(Sum("value"), Value(ZERO), output_field=MONEY),
        )
        count = agg["count"] or 0
        total_value = self._money(agg["total_value"])
        now = timezone.now()

        items = []
        for row in stale_qs.values(
            "id",
            "display_title",
            "effective_client_id",
            "effective_client_name",
            "value",
            "sent_at",
        )[:50]:
            title = row["display_title"] or f"Proposal {row['id']}"
            sent_at = row["sent_at"]
            days = int((now - sent_at).total_seconds() / 86400) if sent_at else 0
            items.append(
                {
                    "id": row["id"],
                    "title": title,
                    "client_id": row["effective_client_id"],
                    "client_name": row["effective_client_name"],
                    "value": self._money(row["value"]),
                    "sent_at": sent_at,
                    "days_waiting": days,
                }
            )

        if count:
            message = (
                f"{count} proposal{'s' if count != 1 else ''} awaiting response "
                f"for {STALE_DAYS}+ days. Total value: ${total_value:,.2f}. Follow up."
            )
        else:
            message = "No stale proposals."

        return {
            "count": count,
            "total_value": total_value,
            "message": message,
            "items": items,
        }

    def _period_detail_queryset(self, qs, params):
        return qs.filter(
            self._date_range_q("created_at", params)
            | self._date_range_q("sent_at", params)
            | self._date_range_q("approved_at", params)
            | self._date_range_q("rejected_at", params)
            | self._date_range_q("quote__converted_at", params)
            | Q(status=ProposalStatusChoices.SENT)
        )

    def _build_report(self, qs, params):
        created_period_q = self._date_range_q("created_at", params)
        sent_period_q = self._date_range_q("sent_at", params)
        approved_period_q = self._date_range_q("approved_at", params)
        rejected_period_q = self._date_range_q("rejected_at", params)
        converted_period_q = self._date_range_q("quote__converted_at", params)

        won_period_q = Q(status__in=WON_STATUSES) & (
            approved_period_q
            | (
                Q(approved_at__isnull=True)
                & Q(status=ProposalStatusChoices.CONVERTED)
                & converted_period_q
            )
        )
        lost_period_q = Q(status__in=LOST_STATUSES) & rejected_period_q

        closed_q = Q(sent_at__isnull=False) & (
            (Q(status__in=WON_STATUSES) & approved_period_q) | lost_period_q
        )
        close_at = Coalesce(F("approved_at"), F("rejected_at"))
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

        agg = qs.aggregate(
            draft_count=Count("id", filter=created_period_q),
            period_sent_count=Count("id", filter=sent_period_q),
            sent_count=Count(
                "id",
                filter=sent_stage_q,
            ),
            sent_value=Coalesce(
                Sum(
                    "value",
                    filter=sent_period_q,
                ),
                Value(ZERO),
                output_field=MONEY,
            ),
            approved_count=Count(
                "id",
                filter=approved_stage_q,
            ),
            converted_count=Count(
                "id",
                filter=converted_stage_q,
            ),
            won_count=Count("id", filter=won_period_q),
            won_value=Coalesce(
                Sum("value", filter=won_period_q),
                Value(ZERO),
                output_field=MONEY,
            ),
            lost_count=Count("id", filter=lost_period_q),
            lost_value=Coalesce(
                Sum("value", filter=lost_period_q),
                Value(ZERO),
                output_field=MONEY,
            ),
            pipeline_value=Coalesce(
                Sum("value", filter=Q(status=ProposalStatusChoices.SENT)),
                Value(ZERO),
                output_field=MONEY,
            ),
            avg_time_to_close_days=Avg(days_to_close, filter=closed_q),
            not_sent_count=Count("id", filter=not_sent_q),
            not_sent_value=Coalesce(
                Sum("value", filter=not_sent_q),
                Value(ZERO),
                output_field=MONEY,
            ),
            client_reviewing_count=Count("id", filter=client_reviewing_q),
            client_reviewing_value=Coalesce(
                Sum("value", filter=client_reviewing_q),
                Value(ZERO),
                output_field=MONEY,
            ),
            rejected_stage_count=Count("id", filter=rejected_stage_q),
            rejected_stage_value=Coalesce(
                Sum("value", filter=rejected_stage_q),
                Value(ZERO),
                output_field=MONEY,
            ),
            not_converted_count=Count("id", filter=not_converted_q),
            not_converted_value=Coalesce(
                Sum("value", filter=not_converted_q),
                Value(ZERO),
                output_field=MONEY,
            ),
        )

        won_count = agg["won_count"] or 0
        lost_count = agg["lost_count"] or 0
        won_value = self._money(agg["won_value"])
        decisions = won_count + lost_count

        draft_count = agg["draft_count"] or 0
        sent_count = agg["sent_count"] or 0
        approved_count = agg["approved_count"] or 0
        converted_count = agg["converted_count"] or 0

        avg_deal = (won_value / won_count).quantize(ZERO) if won_count else ZERO
        avg_close = agg["avg_time_to_close_days"]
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
                agg["not_sent_count"],
                agg["not_sent_value"],
            ),
            self._loss_payload(
                "client_reviewing",
                "Sent awaiting client response, revision, or expiry",
                agg["client_reviewing_count"],
                agg["client_reviewing_value"],
            ),
            self._loss_payload(
                "rejected",
                "Rejected proposals",
                agg["rejected_stage_count"],
                agg["rejected_stage_value"],
            ),
            self._loss_payload(
                "not_converted",
                "Approved but not converted to order",
                agg["not_converted_count"],
                agg["not_converted_value"],
            ),
        ]

        return {
            "period": {
                "selection": params["resolved_period"],
                "label": params["resolved_label"],
                "date_from": params["resolved_date_from"],
                "date_to": params["resolved_date_to"],
            },
            "metrics": {
                "proposals_sent_count": agg["period_sent_count"] or 0,
                "proposals_sent_value": self._money(agg["sent_value"]),
                "proposals_won_count": won_count,
                "proposals_won_value": won_value,
                "proposals_lost_count": lost_count,
                "proposals_lost_value": self._money(agg["lost_value"]),
                "win_rate": self._pct(won_count, decisions),
                "avg_deal_size": avg_deal,
                "avg_time_to_close_days": round(float(avg_close or 0), 2),
                "pipeline_value": self._money(agg["pipeline_value"]),
            },
            "funnel": {
                "draft": {
                    "count": draft_count,
                    "conversion_from_previous_pct": None,
                    "dropoff_from_previous_count": None,
                    "dropoff_from_previous_pct": None,
                },
                "sent": {
                    "count": sent_count,
                    "conversion_from_previous_pct": self._pct(sent_count, draft_count),
                    "dropoff_from_previous_count": dropoffs[0]["count"],
                    "dropoff_from_previous_pct": dropoffs[0]["percentage"],
                },
                "approved": {
                    "count": approved_count,
                    "conversion_from_previous_pct": self._pct(
                        approved_count, sent_count
                    ),
                    "dropoff_from_previous_count": dropoffs[1]["count"],
                    "dropoff_from_previous_pct": dropoffs[1]["percentage"],
                },
                "converted": {
                    "count": converted_count,
                    "conversion_from_previous_pct": self._pct(
                        converted_count, approved_count
                    ),
                    "dropoff_from_previous_count": dropoffs[2]["count"],
                    "dropoff_from_previous_pct": dropoffs[2]["percentage"],
                },
                "dropoffs": dropoffs,
                "biggest_dropoff": max(dropoffs, key=lambda item: item["count"])
                if dropoffs
                else None,
                "loss_reasons": loss_reasons,
                "biggest_loss_reason": max(
                    loss_reasons,
                    key=lambda item: item["count"],
                )
                if loss_reasons
                else None,
            },
            "stale_proposals": self._build_stale(qs),
        }

    def list(self, request, *args, **kwargs):
        params = self._parse_query(request)
        qs = self.filter_queryset(self.get_queryset())
        payload = self._build_report(qs, params)
        return Response(self.get_serializer(payload).data)

    @decorators.action(detail=False, methods=["get"], url_path="export/xlsx")
    def export_xlsx(self, request, *args, **kwargs):
        params = self._parse_query(request)
        detail_qs = self._period_detail_queryset(
            self.filter_queryset(self.get_queryset()),
            params,
        )
        if not detail_qs.exists():
            return HttpResponse("No data to export", status=204)
        return super().export_xlsx(
            request,
            queryset=detail_qs,
            columns=[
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
            ],
            rename_columns={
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
            },
            ordered_column=["id"],
            filename=f"Proposal Pipeline {params['resolved_label']}",
        )
