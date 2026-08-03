"""Pipeline metrics report API views."""

from decimal import Decimal

from django.db.models import (
    Avg,
    Case,
    Count,
    DecimalField,
    DurationField,
    ExpressionWrapper,
    F,
    Q,
    Sum,
    Value,
    When,
)
from django.db.models.functions import Coalesce
from rest_framework.response import Response

from app.utils.filters import client_company_audience_lookups
from app.utils.views import BaseModelViewSet
from quoting.models import Proposal, ProposalStatusChoices


class PipelineMetricsReportViewSet(BaseModelViewSet):
    """Return all-time proposal pipeline metrics."""

    http_method_names = ["get", "head", "options"]
    audience_lookups = client_company_audience_lookups("client")

    def get_queryset(self):
        return Proposal.objects.select_related("quote")

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        sent = Q(sent_at__isnull=False)
        won = (
            Q(approved_at__isnull=False)
            | Q(converted_at__isnull=False)
            | Q(status=ProposalStatusChoices.CONVERTED)
        )
        lost = Q(rejected_at__isnull=False)
        pipeline = (
            Q(status=ProposalStatusChoices.SENT)
            & sent
            & Q(approved_at__isnull=True)
            & Q(rejected_at__isnull=True)
            & Q(converted_at__isnull=True)
        )
        zero = Value(
            Decimal("0.000"),
            output_field=DecimalField(max_digits=16, decimal_places=3),
        )

        metrics = queryset.aggregate(
            total_proposals=Count("id", distinct=True),
            sent_count=Count("id", filter=sent, distinct=True),
            sent_value=Coalesce(Sum("quote__total", filter=sent), zero),
            won_count=Count("id", filter=won, distinct=True),
            won_value=Coalesce(Sum("quote__total", filter=won), zero),
            lost_count=Count("id", filter=lost, distinct=True),
            lost_value=Coalesce(Sum("quote__total", filter=lost), zero),
            pipeline_count=Count("id", filter=pipeline, distinct=True),
            pipeline_value=Coalesce(Sum("quote__total", filter=pipeline), zero),
        )

        decided = queryset.annotate(
            decision_at=Case(
                When(approved_at__isnull=False, then=F("approved_at")),
                When(rejected_at__isnull=False, then=F("rejected_at")),
            )
        ).filter(
            sent_at__isnull=False,
            decision_at__isnull=False,
            decision_at__gte=F("sent_at"),
        )
        average_duration = decided.aggregate(
            value=Avg(
                ExpressionWrapper(
                    F("decision_at") - F("sent_at"),
                    output_field=DurationField(),
                )
            )
        )["value"]

        won_count = metrics["won_count"]
        lost_count = metrics["lost_count"]
        sent_count = metrics["sent_count"]
        total_proposals = metrics["total_proposals"]
        decisions = won_count + lost_count

        return Response(
            {
                "proposals_sent": {
                    "count": sent_count,
                    "total_value": f'{metrics["sent_value"]:.3f}',
                },
                "proposals_won": {
                    "count": won_count,
                    "total_value": f'{metrics["won_value"]:.3f}',
                },
                "proposals_lost": {
                    "count": lost_count,
                    "total_value": f'{metrics["lost_value"]:.3f}',
                },
                "win_rate": round(won_count / decisions * 100, 2) if decisions else 0,
                "average_deal_size": (
                    f'{metrics["won_value"] / won_count:.3f}'
                    if won_count
                    else "0.000"
                ),
                "average_time_to_close_days": (
                    round(average_duration.total_seconds() / 86400, 2)
                    if average_duration
                    else 0
                ),
                "pipeline": {
                    "count": metrics["pipeline_count"],
                    "total_value": f'{metrics["pipeline_value"]:.3f}',
                },
                "conversion_by_stage": {
                    "draft_to_sent": (
                        round(sent_count / total_proposals * 100, 2)
                        if total_proposals
                        else 0
                    ),
                    "sent_to_approved": (
                        round(won_count / sent_count * 100, 2)
                        if sent_count
                        else 0
                    ),
                },
            }
        )
 
