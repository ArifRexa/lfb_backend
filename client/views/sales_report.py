from __future__ import annotations

from django.db import transaction
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import serializers, status
from rest_framework.exceptions import PermissionDenied
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from client.services.sales_report_extractor import (
    SalesReportFormatError,
    extract_sales_report,
    persist_sales_report,
    save_sales_report,
)
from client.models import AdditionalStoreInfo
from user.constants import UserRoleChoices


class AdditionalStoreInfoSerializer(serializers.ModelSerializer):
    client_id = serializers.IntegerField(read_only=True)
    client_name = serializers.CharField(source="client.name", read_only=True)
    client_email = serializers.EmailField(source="client.email", read_only=True)

    class Meta:
        model = AdditionalStoreInfo
        fields = [
            "id",
            "client_id",
            "client_name",
            "client_email",
            "store_name",
            "last_week_sells_info",
            "updated_at",
        ]


class SalesReportUploadSerializer(serializers.Serializer):
    file = serializers.FileField(
        required=True,
        help_text="Hattie B's sales report workbook in .xlsx format.",
    )

    def validate_file(self, value):
        if not value.name.lower().endswith(".xlsx"):
            raise serializers.ValidationError("File must have an .xlsx extension.")
        if value.size > 10 * 1024 * 1024:
            raise serializers.ValidationError("File size must not exceed 10 MB.")
        return value

    def create(self, validated_data):
        uploaded_file = validated_data["file"]
        client = self.context["request"].user
        if client.role != UserRoleChoices.CLIENT:
            raise serializers.ValidationError(
                "Only authenticated client users can upload sales reports."
            )
        if not client.name.strip():
            raise serializers.ValidationError(
                "The authenticated client must have a name matching an Excel store."
            )

        try:
            extracted = extract_sales_report(uploaded_file)
        except SalesReportFormatError as exc:
            raise serializers.ValidationError({"file": str(exc)}) from exc

        try:
            with transaction.atomic():
                database_result = persist_sales_report(extracted)
                uploaded_file.seek(0)
                saved_file = save_sales_report(uploaded_file)
        except SalesReportFormatError as exc:
            raise serializers.ValidationError({"file": str(exc)}) from exc

        return {"file": saved_file, "database": database_result, **extracted}


class SalesReportExtractView(APIView):
    parser_classes = [MultiPartParser, FormParser]

    @extend_schema(
        summary="Upload and extract a sales report",
        description=(
            "Save an Excel sales report locally and return its latest day data "
            "grouped by week, store, and item, matching the notebook output. "
            "Excel store names are matched to admin-managed ClientStore records, "
            "then each mapped client's AdditionalStoreInfo is updated under the "
            "normalized week key."
        ),
        request=SalesReportUploadSerializer,
        responses={
            200: OpenApiResponse(description="Sales report extracted successfully."),
            400: OpenApiResponse(description="Invalid file or workbook structure."),
        },
        tags=["Client - Sales Reports"],
    )
    def post(self, request):
        serializer = SalesReportUploadSerializer(
            data=request.data,
            context={"request": request},
        )
        serializer.is_valid(raise_exception=True)
        result = serializer.save()
        return Response(result, status=status.HTTP_200_OK)


class ClientAdditionalStoreInfoView(APIView):
    @extend_schema(
        summary="Get a client's additional store information",
        description=(
            "Return AdditionalStoreInfo for the supplied client user ID. "
            "Client users may only request their own record."
        ),
        responses={
            200: AdditionalStoreInfoSerializer,
            403: OpenApiResponse(description="A client requested another client."),
            404: OpenApiResponse(description="Additional store information not found."),
        },
        tags=["Client - Sales Reports"],
    )
    def get(self, request, client_id: int):
        if request.user.role == UserRoleChoices.CLIENT and request.user.id != client_id:
            raise PermissionDenied(
                "Client users can only access their own additional store information."
            )

        store_info = get_object_or_404(
            AdditionalStoreInfo.objects.select_related("client"),
            client_id=client_id,
        )
        return Response(AdditionalStoreInfoSerializer(store_info).data)
