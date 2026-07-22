from __future__ import annotations

from app.utils.filters import client_company_audience_lookups
from app.utils.views import BaseModelViewSet
from client.filters import RestockSuggestionFilterSet
from client.models import RestockSuggestion
from client.serializers import RestockSuggestionSerializer


class RestockSuggestionViewSet(BaseModelViewSet):
    queryset = RestockSuggestion.objects.all()
    serializer_class = RestockSuggestionSerializer
    filterset_class = RestockSuggestionFilterSet
    search_fields = ["client__name", "client__email"]
    ordering = ["-id"]
    audience_lookups = client_company_audience_lookups("client")
