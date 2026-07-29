from django.db.models import Q
from django_filters import rest_framework as filters

from quoting.models import Proposal, ProposalTemplateType


class ProposalPipelineFilterSet(filters.FilterSet):
    client = filters.NumberFilter(method="filter_client")
    prepared_by = filters.NumberFilter(field_name="quote__prepared_by_id")
    proposal_type = filters.ChoiceFilter(
        choices=ProposalTemplateType.choices,
        method="filter_proposal_type",
    )

    class Meta:
        model = Proposal
        fields = [
            "client",
            "prepared_by",
            "proposal_type",
        ]

    def filter_client(self, queryset, name, value):
        return queryset.filter(Q(client_id=value) | Q(quote__client_id=value))

    def filter_proposal_type(self, queryset, name, value):
        return queryset.filter(proposal_type=value)
