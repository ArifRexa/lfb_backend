from __future__ import annotations

from app.utils.views import BaseModelViewSet
from client.filters import RestockSuggestionFilterSet
from client.models import RestockSuggestion
from client.serializers import RestockSuggestionSerializer
from user.constants import UserRoleChoices


class RestockSuggestionViewSet(BaseModelViewSet):
    queryset = RestockSuggestion.objects.all()
    serializer_class = RestockSuggestionSerializer
    filterset_class = RestockSuggestionFilterSet
    search_fields = ["client__name", "client__email"]
    ordering = ["-id"]

    def get_queryset(self):
        qs = super().get_queryset()
        user = self.request.user
        if user and user.role == UserRoleChoices.CLIENT:
            qs = qs.filter(client=user)
        elif user and user.role in [
            UserRoleChoices.COMPANY_ADMIN,
            UserRoleChoices.COMPANY_MANAGER,
        ]:
            if user.company:
                qs = qs.filter(client__company=user.company)
            else:
                qs = qs.filter(client=user)
        return qs
