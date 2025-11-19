"""
Views for importing projects and tasks from Excel files.
"""
from __future__ import annotations

from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework import status
from rest_framework.parsers import MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from project.serializers.import_excel import (
    BulkExcelImportSerializer,
    ExcelImportSerializer,
)


@extend_schema_view(
    post=extend_schema(
        summary="Import project from Excel file",
        description=(
            "Upload an Asana Excel export file to create a project with tasks. "
            "The file should be in the standard Asana export format (.xlsx)."
        ),
        request=ExcelImportSerializer,
        responses={
            200: {
                "type": "object",
                "properties": {
                    "projects_created": {"type": "integer"},
                    "projects_updated": {"type": "integer"},
                    "tasks_created": {"type": "integer"},
                    "tasks_updated": {"type": "integer"},
                    "errors": {"type": "array", "items": {"type": "string"}},
                },
            }
        },
    )
)
class ExcelImportView(APIView):
    """Upload and import a single Excel file."""

    permission_classes = [IsAuthenticated]
    parser_classes = [MultiPartParser]

    def post(self, request):
        """Handle Excel file upload and import."""
        serializer = ExcelImportSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        # Process the import
        stats = serializer.save()

        return Response(
            {
                "message": "Import completed successfully",
                "stats": stats,
            },
            status=status.HTTP_200_OK,
        )


@extend_schema_view(
    post=extend_schema(
        summary="Import multiple projects from Excel files",
        description=(
            "Upload multiple Asana Excel export files to create projects with tasks. "
            "Each file should be in the standard Asana export format (.xlsx)."
        ),
        request=BulkExcelImportSerializer,
        responses={
            200: {
                "type": "object",
                "properties": {
                    "projects_created": {"type": "integer"},
                    "projects_updated": {"type": "integer"},
                    "tasks_created": {"type": "integer"},
                    "tasks_updated": {"type": "integer"},
                    "files_processed": {"type": "integer"},
                    "files_succeeded": {"type": "integer"},
                    "files_failed": {"type": "integer"},
                    "errors": {"type": "array", "items": {"type": "string"}},
                    "details": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "file": {"type": "string"},
                                "project_name": {"type": "string"},
                                "success": {"type": "boolean"},
                            },
                        },
                    },
                },
            }
        },
    )
)
class BulkExcelImportView(APIView):
    """Upload and import multiple Excel files."""

    permission_classes = [IsAuthenticated]
    parser_classes = [MultiPartParser]

    def post(self, request):
        """Handle multiple Excel files upload and import."""
        serializer = BulkExcelImportSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        # Process the imports
        stats = serializer.save()

        return Response(
            {
                "message": f"Processed {stats['files_processed']} files: "
                f"{stats['files_succeeded']} succeeded, {stats['files_failed']} failed",
                "stats": stats,
            },
            status=status.HTTP_200_OK,
        )
