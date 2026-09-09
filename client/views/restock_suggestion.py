from __future__ import annotations

from django.db.models import Count, Q, Sum
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from app.utils.filters import client_company_audience_lookups
from app.utils.views import BaseModelViewSet
from client.constants import RestockSuggestionStatusChoices
from client.filters import RestockSuggestionFilterSet, RestockSuggestionItemFilterSet
from client.models import RestockSuggestion, RestockSuggestionItem
from client.serializers import RestockSuggestionSerializer
from client.serializers.restock_suggestion import (
    RestockSuggestionItemSerializer,
    RestockSuggestionListSerializer,
)
from client.services.restock_suggestion import refresh_restock_suggestion_items
from client.services.sales_report_email import (
    send_low_quantity_rejection_email,
    send_restock_suggestion_email,
)
from user.constants import UserRoleChoices


class RestockSuggestionViewSet(BaseModelViewSet):
    queryset = RestockSuggestion.objects.with_items().all()
    serializer_class = RestockSuggestionSerializer
    filterset_class = RestockSuggestionFilterSet
    search_fields = ["client__name", "client__email"]
    ordering = ["-id"]
    audience_lookups = client_company_audience_lookups("client")

    action_serializers = {
        "list": RestockSuggestionListSerializer,
    }

    action_querysets = {
        "list": RestockSuggestion.objects.annotate(
            count_items=Count("items", filter=Q(items__is_active=True)),
            total_sold=Sum("items__quantity_sold"),
            total_suggested=Sum(
                "items__quantity_suggested", filter=Q(items__is_active=True)
            ),
        )
    }

    def get_queryset(self):
        qs = super().get_queryset()
        user = self.request.user
        if user and getattr(user, "role", None) in [
            UserRoleChoices.CLIENT,
            UserRoleChoices.COMPANY_ADMIN,
            UserRoleChoices.COMPANY_MANAGER,
        ]:
            # clients see the suggestions that have been sent to them
            qs = qs.filter(email_sent_at__isnull=False).filter(
                status__in=[
                    RestockSuggestionStatusChoices.EMAIL_SENT,
                    RestockSuggestionStatusChoices.REVIEW,
                    RestockSuggestionStatusChoices.CLIENT_APPROVED,
                    RestockSuggestionStatusChoices.APPROVED,
                    RestockSuggestionStatusChoices.REJECTED,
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

    @extend_schema(
        summary="Reject suggestion for low quantity and email the client",
        description=(
            "Send the low-quantity rejection email to the client linked to this "
            "RestockSuggestion, then mark the suggestion as rejected. Releases any "
            "reserved inventory via the existing reject status hooks."
        ),
        request=None,
        responses={
            200: RestockSuggestionSerializer,
            400: OpenApiResponse(
                description="Already terminal, missing store info, or send failure."
            ),
            404: OpenApiResponse(description="Restock suggestion not found."),
        },
        tags=["Client - Restock Suggestions"],
    )
    @action(detail=True, methods=["post"], url_path="reject-low-quantity")
    def reject_low_quantity(self, request, *args, **kwargs):
        restock_suggestion = self.get_object()
        if restock_suggestion.status in {
            RestockSuggestionStatusChoices.APPROVED,
            RestockSuggestionStatusChoices.REJECTED,
        }:
            raise ValidationError(
                {
                    "detail": (
                        f"Cannot reject a suggestion with status "
                        f"'{restock_suggestion.status}'."
                    )
                }
            )

        try:
            send_low_quantity_rejection_email(restock_suggestion)
        except ValueError as exc:
            raise ValidationError({"detail": str(exc)}) from exc
        except Exception as exc:
            raise ValidationError(
                {"detail": f"Failed to send rejection email: {exc}"}
            ) from exc

        restock_suggestion.status = RestockSuggestionStatusChoices.REJECTED
        restock_suggestion.save()

        restock_suggestion.refresh_from_db()
        serializer = self.get_serializer(restock_suggestion)
        return Response(serializer.data, status=status.HTTP_200_OK)

    @extend_schema(
        summary="Rerun restock quantities after inventory changes",
        description=(
            "Release this pending suggestion's inventory holds, recalculate "
            "suggested quantities from current available stock, and re-reserve. "
            "Only allowed while the suggestion is pending."
        ),
        request=None,
        responses={
            200: RestockSuggestionSerializer,
            400: OpenApiResponse(description="Suggestion is not pending."),
            404: OpenApiResponse(description="Restock suggestion not found."),
        },
        tags=["Client - Restock Suggestions"],
    )
    @action(detail=True, methods=["post"], url_path="refresh")
    def refresh(self, request, *args, **kwargs):
        restock_suggestion = self.get_object()
        if restock_suggestion.status != RestockSuggestionStatusChoices.PENDING:
            raise ValidationError(
                {
                    "detail": (
                        f"Cannot refresh a suggestion with status "
                        f"'{restock_suggestion.status}'."
                    )
                }
            )

        refresh_restock_suggestion_items(restock_suggestion)
        restock_suggestion = self.get_queryset().get(pk=restock_suggestion.pk)
        serializer = self.get_serializer(restock_suggestion)
        return Response(serializer.data, status=status.HTTP_200_OK)


class RestockSuggestionItemViewSet(BaseModelViewSet):
    """Read-only restock lines. Writes go through nested ``items`` on the suggestion."""

    serializer_class = RestockSuggestionItemSerializer
    queryset = (
        RestockSuggestionItem.objects.with_quantity_reserved()
        .select_related("product", "restock_suggestion")
        .prefetch_related("product__inventory_locations")
        .order_by("restock_suggestion_id", "ordering", "id")
    )
    http_method_names = ["get"]
    filterset_class = RestockSuggestionItemFilterSet
    search_fields = ["product_name", "toast_product_identifier", "product__sku"]
    audience_lookups = client_company_audience_lookups("restock_suggestion__client")
