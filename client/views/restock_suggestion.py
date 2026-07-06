from __future__ import annotations

from django.conf import settings
from django.core import signing
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import decorators, permissions, serializers, status
from rest_framework.response import Response

from app.utils.serializers import BaseModelSerializer
from app.utils.views import BaseModelViewSet
from client.models import RestockSuggestion
from client.services.restock_suggestion import (
    approve_restock_suggestion,
    reject_restock_suggestion,
    review_restock_suggestion,
    validate_restock_approval_token,
    validate_restock_edit_token,
    validate_restock_rejection_token,
)
from user.constants import UserRoleChoices


class RestockSuggestionSerializer(BaseModelSerializer):
    client_name = serializers.CharField(source="client.name", read_only=True)
    client_email = serializers.EmailField(source="client.email", read_only=True)
    items = serializers.ListField(child=serializers.DictField())

    class Meta:
        model = RestockSuggestion
        fields = "__all__"
        read_only_fields = [
            "pending_at",
            "review_at",
            "approved_at",
            "rejected_at",
            "email_sent_at",
            "approved_with_edits_at",
        ]

    # @transaction.atomic
    # def update(self, instance, validated_data):
    #     new_status = validated_data.get("status")
    #     instance = super().update(instance, validated_data)
    #     if not new_status:
    #         return instance

    #     if new_status == RestockSuggestion.RestockSuggestionStatusChoices.APPROVED:
    #         instance = approve_restock_suggestion(instance)
    #         create_co_order_from_restock_suggestion(instance)
    #         return instance

    #     if new_status == RestockSuggestion.RestockSuggestionStatusChoices.REVIEW:
    #         return review_restock_suggestion(instance)

    #     if new_status == RestockSuggestion.RestockSuggestionStatusChoices.REJECTED:
    #         return reject_restock_suggestion(instance)

    #     now = timezone.now()
    #     update_fields = ["review_at", "updated_at"]
    #     instance.review_at = now
    #     if new_status == RestockSuggestion.RestockSuggestionStatusChoices.PENDING:
    #         instance.review_at = None
    #         instance.approved_at = None
    #         instance.rejected_at = None
    #         update_fields.extend(["approved_at", "rejected_at"])
    #     instance.save(update_fields=update_fields)
    #     return instance


class RestockSuggestionStatusSerializer(serializers.Serializer):
    status = serializers.ChoiceField(
        choices=RestockSuggestion.RestockSuggestionStatusChoices.choices
    )


class RestockSuggestionViewSet(BaseModelViewSet):
    queryset = RestockSuggestion.objects.select_related("client").all()
    serializer_class = RestockSuggestionSerializer
    filterset_class = None
    filterset_fields = ["client", "status"]
    search_fields = ["client__name", "client__email"]
    ordering = ["-id"]

    def filter_queryset(self, queryset):
        queryset = super().filter_queryset(queryset)
        if self.action == "list":
            return queryset.order_by("-id")[:1]
        return queryset

    def get_queryset(self):
        queryset = super().get_queryset()
        if getattr(self.request.user, "role", None) == UserRoleChoices.CLIENT:
            return queryset.filter(client=self.request.user)
        return queryset

    def perform_create(self, serializer):
        if self.request.user.role == UserRoleChoices.CLIENT:
            serializer.save(client=self.request.user)
            return
        serializer.save()

    def perform_update(self, serializer):
        if self.request.user.role == UserRoleChoices.CLIENT:
            serializer.save(client=self.request.user)
            return
        serializer.save()

    @extend_schema(
        summary="Update the status of a restock suggestion",
        request=RestockSuggestionStatusSerializer,
        responses={200: RestockSuggestionSerializer},
    )
    @decorators.action(detail=True, methods=["patch"], url_path="status")
    def update_status(self, request, pk=None):
        status_serializer = RestockSuggestionStatusSerializer(data=request.data)
        status_serializer.is_valid(raise_exception=True)

        restock_suggestion = self.get_object()
        serializer = self.get_serializer(
            restock_suggestion,
            data={"status": status_serializer.validated_data["status"]},
            partial=True,
        )
        serializer.is_valid(raise_exception=True)
        self.perform_update(serializer)
        return Response(serializer.data)

    @extend_schema(
        summary="Approve a restock suggestion from a signed email link",
        responses={
            302: OpenApiResponse(description="Redirect to the client portal."),
            400: OpenApiResponse(description="Missing, invalid, or expired token."),
            404: OpenApiResponse(description="Restock suggestion not found."),
        },
    )
    @decorators.action(
        detail=True,
        methods=["get"],
        permission_classes=[permissions.AllowAny],
        authentication_classes=[],
        url_path="approve",
    )
    def approve(self, request, pk=None):
        token = request.query_params.get("token", "")
        if not token:
            return Response(
                {"error": "Missing approval token."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            validate_restock_approval_token(token, int(pk))
        except (signing.BadSignature, signing.SignatureExpired, ValueError):
            return Response(
                {"error": "Invalid or expired approval token."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # with transaction.atomic():
        #     restock_suggestion = get_object_or_404(
        #         RestockSuggestion.objects.select_for_update(),
        #         pk=pk,
        #     )
        #     approve_restock_suggestion(restock_suggestion)

        obj: RestockSuggestion = self.get_object()
        obj.status = RestockSuggestion.RestockSuggestionStatusChoices.APPROVED
        obj.save()

        frontend_url = settings.FRONTEND_URL.rstrip("/")
        return redirect(
            f"{frontend_url}/restock-suggestions/{restock_suggestion.id}"
            "?status=approved"
        )

    @extend_schema(
        summary="Open a restock suggestion editor from a signed email link",
        responses={
            302: OpenApiResponse(description="Redirect to the client portal editor."),
            400: OpenApiResponse(description="Missing, invalid, or expired token."),
            404: OpenApiResponse(description="Restock suggestion not found."),
        },
    )
    @decorators.action(
        detail=True,
        methods=["get"],
        permission_classes=[permissions.AllowAny],
        authentication_classes=[],
        url_path="edit",
    )
    def edit(self, request, pk=None):
        token = request.query_params.get("token", "")
        if not token:
            return Response(
                {"error": "Missing edit token."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            validate_restock_edit_token(token, int(pk))
        except (signing.BadSignature, signing.SignatureExpired, ValueError):
            return Response(
                {"error": "Invalid or expired edit token."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        with transaction.atomic():
            restock_suggestion = get_object_or_404(
                RestockSuggestion.objects.select_for_update(),
                pk=pk,
            )
            review_restock_suggestion(restock_suggestion)

        frontend_url = settings.FRONTEND_URL.rstrip("/")
        return redirect(
            f"{frontend_url}/restock-suggestions/{restock_suggestion.id}/edit"
            "?status=review"
        )

    @extend_schema(
        summary="Reject a restock suggestion from a signed email link",
        responses={
            302: OpenApiResponse(description="Redirect to the client portal."),
            400: OpenApiResponse(description="Missing, invalid, or expired token."),
            404: OpenApiResponse(description="Restock suggestion not found."),
        },
    )
    @decorators.action(
        detail=True,
        methods=["get"],
        permission_classes=[permissions.AllowAny],
        authentication_classes=[],
        url_path="reject",
    )
    def reject(self, request, pk=None):
        token = request.query_params.get("token", "")
        if not token:
            return Response(
                {"error": "Missing rejection token."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            validate_restock_rejection_token(token, int(pk))
        except (signing.BadSignature, signing.SignatureExpired, ValueError):
            return Response(
                {"error": "Invalid or expired rejection token."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        with transaction.atomic():
            restock_suggestion = get_object_or_404(
                RestockSuggestion.objects.select_for_update(),
                pk=pk,
            )
            reject_restock_suggestion(restock_suggestion)

        frontend_url = settings.FRONTEND_URL.rstrip("/")
        return redirect(
            f"{frontend_url}/restock-suggestions/{restock_suggestion.id}"
            "?status=rejected"
        )
