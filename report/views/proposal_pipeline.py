"""Proposal pipeline report API views."""

from django.http import HttpResponse
from rest_framework import decorators, viewsets
from rest_framework.response import Response

from app.utils.views import ExportMixin
from quoting.models import Proposal
from report.filters import ProposalPipelineFilterSet
from report.serializers.proposal_pipeline import (
    ProposalPipelineQuerySerializer,
    ProposalPipelineReportSerializer,
)
from report.services.proposal_pipeline import (
    EXPORT_COLUMNS,
    EXPORT_COLUMN_LABELS,
    ProposalPipelineReport,
    proposal_pipeline_queryset,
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

    @staticmethod
    def _parse_query(request):
        query = ProposalPipelineQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        return query.validated_data

    def get_queryset(self):
        return proposal_pipeline_queryset()

    def list(self, request, *args, **kwargs):
        params = self._parse_query(request)
        report = ProposalPipelineReport(
            self.filter_queryset(self.get_queryset()),
            params,
        )
        payload = report.build()
        return Response(self.get_serializer(payload).data)

    @decorators.action(detail=False, methods=["get"], url_path="export/xlsx")
    def export_xlsx(self, request, *args, **kwargs):
        params = self._parse_query(request)
        report = ProposalPipelineReport(
            self.filter_queryset(self.get_queryset()),
            params,
        )
        detail_queryset = report.export_queryset()
        if not detail_queryset.exists():
            return HttpResponse("No data to export", status=204)
        return super().export_xlsx(
            request,
            queryset=detail_queryset,
            columns=EXPORT_COLUMNS,
            rename_columns=EXPORT_COLUMN_LABELS,
            ordered_column=["id"],
            filename=f"Proposal Pipeline {params['resolved_label']}",
        )
