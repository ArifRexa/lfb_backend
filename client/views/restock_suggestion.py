from __future__ import annotations

from django.db.models import Q
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from app.utils.filters import client_company_audience_lookups
from app.utils.views import BaseModelViewSet
from client.filters import RestockSuggestionFilterSet
from client.models import RestockSuggestion
from client.serializers import RestockSuggestionSerializer
from client.services.sales_report_email import send_restock_suggestion_email
from user.constants import UserRoleChoices


class RestockSuggestionViewSet(BaseModelViewSet):
    queryset = RestockSuggestion.objects.all()
    serializer_class = RestockSuggestionSerializer
    filterset_class = RestockSuggestionFilterSet
    search_fields = ["client__name", "client__email"]
    ordering = ["-id"]
    audience_lookups = client_company_audience_lookups("client")

    def get_queryset(self):
        qs = super().get_queryset()
        user = self.request.user
        if user and getattr(user, "role", None) in [
            UserRoleChoices.CLIENT,
            UserRoleChoices.COMPANY_ADMIN,
            UserRoleChoices.COMPANY_MANAGER,
        ]:
            qs = qs.filter(
                status__in=[
                    RestockSuggestion.RestockSuggestionStatusChoices.EMAIL_SENT,
                    RestockSuggestion.RestockSuggestionStatusChoices.REVIEW,
                    RestockSuggestion.RestockSuggestionStatusChoices.CLIENT_APPROVED,
                    RestockSuggestion.RestockSuggestionStatusChoices.APPROVED,
                    RestockSuggestion.RestockSuggestionStatusChoices.REJECTED,
                ]
            )
        return qs

    @extend_schema(
        summary="Send restock email for one suggestion",
        description=(
            "Send the restock suggestion email to the single client linked to this "
            "RestockSuggestion. Extraction/auto-send remains muted; this endpoint is "
            "the manual send path for one client at a time."
        ),
        request=None,
        responses={
            200: RestockSuggestionSerializer,
            400: OpenApiResponse(description="Missing store history or send failure."),
            404: OpenApiResponse(description="Restock suggestion not found."),
        },
        tags=["Client - Restock Suggestions"],
    )
    @action(detail=True, methods=["post"], url_path="send-email")
    def send_email(self, request, *args, **kwargs):
        restock_suggestion = self.get_object()
        if (
            request.data.get("client_id") is not None
            and int(request.data["client_id"]) != restock_suggestion.client_id
        ):
            raise ValidationError(
                {
                    "client_id": (
                        "client_id does not match this restock suggestion's client."
                    )
                }
            )

        try:
            send_restock_suggestion_email(restock_suggestion)
        except ValueError as exc:
            raise ValidationError({"detail": str(exc)}) from exc
        except Exception as exc:
            raise ValidationError(
                {"detail": f"Failed to send restock email: {exc}"}
            ) from exc

        restock_suggestion.refresh_from_db()
        serializer = self.get_serializer(restock_suggestion)
        return Response(serializer.data, status=status.HTTP_200_OK)
