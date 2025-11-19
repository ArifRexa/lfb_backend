"""
Serializers for importing projects and tasks from Excel files.
"""
from __future__ import annotations

from rest_framework import serializers

from project.utils.excel_import import AsanaExcelImporter


class ExcelImportSerializer(serializers.Serializer):
    """Serializer for uploading and importing Excel files."""

    file = serializers.FileField(
        required=True,
        help_text="Excel file (.xlsx) containing Asana export data",
    )
    project_name = serializers.CharField(
        required=False,
        allow_blank=True,
        max_length=255,
        help_text="Name for the project. If not provided, uses the filename.",
    )
    client_email = serializers.EmailField(
        required=False,
        allow_blank=True,
        help_text="Email of the client who owns this project",
    )

    def validate_file(self, value):
        """Validate that the uploaded file is an Excel file."""
        if not value.name.endswith(".xlsx"):
            raise serializers.ValidationError(
                "File must be an Excel file with .xlsx extension"
            )

        # Check file size (max 10MB)
        max_size = 10 * 1024 * 1024  # 10MB
        if value.size > max_size:
            raise serializers.ValidationError(
                f"File size must not exceed {max_size / (1024 * 1024):.0f}MB"
            )

        return value

    def create(self, validated_data):
        """Process the Excel file and import data."""
        file = validated_data["file"]
        project_name = validated_data.get("project_name") or file.name.replace(
            ".xlsx", ""
        ).replace("_", " ")
        client_email = validated_data.get("client_email")

        # Initialize importer
        importer = AsanaExcelImporter(client_email=client_email)

        # Save uploaded file temporarily
        import tempfile
        from pathlib import Path

        with tempfile.NamedTemporaryFile(delete=False, suffix=".xlsx") as temp_file:
            for chunk in file.chunks():
                temp_file.write(chunk)
            temp_path = Path(temp_file.name)

        try:
            # Import from the temporary file
            stats = importer.import_from_file(temp_path, project_name=project_name)
            return stats
        finally:
            # Clean up temporary file
            if temp_path.exists():
                temp_path.unlink()


class BulkExcelImportSerializer(serializers.Serializer):
    """Serializer for uploading multiple Excel files."""

    files = serializers.ListField(
        child=serializers.FileField(),
        required=True,
        help_text="List of Excel files (.xlsx) containing Asana export data",
    )
    client_email = serializers.EmailField(
        required=False,
        allow_blank=True,
        help_text="Email of the client who owns these projects",
    )

    def validate_files(self, value):
        """Validate that all uploaded files are Excel files."""
        max_files = 20
        if len(value) > max_files:
            raise serializers.ValidationError(
                f"Cannot upload more than {max_files} files at once"
            )

        for file in value:
            if not file.name.endswith(".xlsx"):
                raise serializers.ValidationError(
                    f"File {file.name} must be an Excel file with .xlsx extension"
                )

            # Check file size (max 10MB per file)
            max_size = 10 * 1024 * 1024  # 10MB
            if file.size > max_size:
                raise serializers.ValidationError(
                    f"File {file.name} size must not exceed {max_size / (1024 * 1024):.0f}MB"
                )

        return value

    def create(self, validated_data):
        """Process multiple Excel files and import data."""
        files = validated_data["files"]
        client_email = validated_data.get("client_email")

        # Initialize importer
        importer = AsanaExcelImporter(client_email=client_email)

        import tempfile
        from pathlib import Path

        results = []

        for file in files:
            project_name = file.name.replace(".xlsx", "").replace("_", " ")

            # Save uploaded file temporarily
            with tempfile.NamedTemporaryFile(
                delete=False, suffix=".xlsx"
            ) as temp_file:
                for chunk in file.chunks():
                    temp_file.write(chunk)
                temp_path = Path(temp_file.name)

            try:
                # Import from the temporary file
                stats = importer.import_from_file(temp_path, project_name=project_name)
                results.append(
                    {
                        "file": file.name,
                        "project_name": project_name,
                        "success": True,
                        "stats": stats,
                    }
                )
            except Exception as e:
                results.append(
                    {
                        "file": file.name,
                        "project_name": project_name,
                        "success": False,
                        "error": str(e),
                    }
                )
            finally:
                # Clean up temporary file
                if temp_path.exists():
                    temp_path.unlink()

        # Combine stats from all imports
        combined_stats = {
            "projects_created": sum(
                r["stats"]["projects_created"] for r in results if r.get("success")
            ),
            "projects_updated": sum(
                r["stats"]["projects_updated"] for r in results if r.get("success")
            ),
            "tasks_created": sum(
                r["stats"]["tasks_created"] for r in results if r.get("success")
            ),
            "tasks_updated": sum(
                r["stats"]["tasks_updated"] for r in results if r.get("success")
            ),
            "errors": [
                error
                for r in results
                if r.get("success")
                for error in r["stats"]["errors"]
            ],
            "files_processed": len(results),
            "files_succeeded": len([r for r in results if r.get("success")]),
            "files_failed": len([r for r in results if not r.get("success")]),
            "details": results,
        }

        return combined_stats
