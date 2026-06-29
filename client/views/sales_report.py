from __future__ import annotations

from drf_spectacular.utils import OpenApiResponse, extend_schema
from django.db import transaction
from rest_framework import serializers, status
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from client.services.sales_report_extractor import (
    SalesReportFormatError,
    extract_sales_report,
    persist_sales_report,
    save_sales_report,
)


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
        try:
            extracted = extract_sales_report(uploaded_file)
        except SalesReportFormatError as exc:
            raise serializers.ValidationError({"file": str(exc)}) from exc

        with transaction.atomic():
            database_result = persist_sales_report(extracted)
            uploaded_file.seek(0)
            saved_file = save_sales_report(uploaded_file)

        return {"file": saved_file, "database": database_result, **extracted}


class SalesReportExtractView(APIView):
    parser_classes = [MultiPartParser, FormParser]

    @extend_schema(
        summary="Upload and extract a sales report",
        description=(
            "Save an Excel sales report locally and return its latest day data "
            "grouped by week, store, and item, matching the notebook output. "
            "Each store is matched to AdditionalStoreInfo.store_name and merged "
            "into last_week_sells_info under the normalized week key."
        ),
        request=SalesReportUploadSerializer,
        responses={
            200: OpenApiResponse(description="Sales report extracted successfully."),
            400: OpenApiResponse(description="Invalid file or workbook structure."),
        },
        tags=["Client - Sales Reports"],
    )
    def post(self, request):
        serializer = SalesReportUploadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        result = serializer.save()
        return Response(result, status=status.HTTP_200_OK)
