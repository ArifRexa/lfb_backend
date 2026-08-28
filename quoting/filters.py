from django_filters import rest_framework as filters

from app.utils.filters import BaseModelFilterSet
from quoting.models import Proposal, Quote


class QuoteFilterSet(BaseModelFilterSet):
    client = filters.BaseCSVFilter(field_name="client", lookup_expr="in")

    class Meta:
        model = Quote
        fields = ["status", "client", "project"]


class ProposalFilterSet(BaseModelFilterSet):
    client = filters.BaseCSVFilter(field_name="client", lookup_expr="in")

    class Meta:
        model = Proposal
        fields = ["quote", "status", "client"]