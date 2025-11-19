"""
Management command to import projects and tasks from Asana Excel exports.
"""
from __future__ import annotations

from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from project.utils.excel_import import AsanaExcelImporter


class Command(BaseCommand):
    help = "Import projects and tasks from Asana Excel export files"

    def add_arguments(self, parser):
        parser.add_argument(
            "path",
            type=str,
            help="Path to Excel file or folder containing Excel files",
        )
        parser.add_argument(
            "--client",
            type=str,
            help="Email of the client who owns these projects",
            default=None,
        )
        parser.add_argument(
            "--project-name",
            type=str,
            help="Name for the project (only used when importing a single file)",
            default=None,
        )

    def handle(self, *args, **options):
        path = Path(options["path"])
        client_email = options["client"]
        project_name = options["project_name"]

        if not path.exists():
            raise CommandError(f"Path does not exist: {path}")

        self.stdout.write(self.style.SUCCESS(f"Starting import from: {path}"))

        # Initialize importer
        importer = AsanaExcelImporter(client_email=client_email)

        try:
            # Import based on path type
            if path.is_file():
                if not path.suffix.lower() == ".xlsx":
                    raise CommandError("File must be an Excel file (.xlsx)")
                stats = importer.import_from_file(path, project_name=project_name)
            elif path.is_dir():
                stats = importer.import_from_folder(path)
            else:
                raise CommandError(f"Invalid path: {path}")

            # Display results
            self._display_stats(stats)

        except Exception as e:
            raise CommandError(f"Import failed: {str(e)}")

    def _display_stats(self, stats: dict):
        """Display import statistics."""
        self.stdout.write(
            self.style.SUCCESS("\n" + "=" * 50)
        )
        self.stdout.write(
            self.style.SUCCESS("Import Complete!")
        )
        self.stdout.write(
            self.style.SUCCESS("=" * 50 + "\n")
        )

        self.stdout.write(f"Projects created: {stats['projects_created']}")
        self.stdout.write(f"Projects updated: {stats['projects_updated']}")
        self.stdout.write(f"Tasks created:    {stats['tasks_created']}")
        self.stdout.write(f"Tasks updated:    {stats['tasks_updated']}")

        if stats["errors"]:
            self.stdout.write(
                self.style.WARNING(f"\nErrors encountered: {len(stats['errors'])}")
            )
            for error in stats["errors"][:10]:  # Show first 10 errors
                self.stdout.write(self.style.ERROR(f"  - {error}"))

            if len(stats["errors"]) > 10:
                self.stdout.write(
                    self.style.WARNING(
                        f"  ... and {len(stats['errors']) - 10} more errors"
                    )
                )
        else:
            self.stdout.write(self.style.SUCCESS("\nNo errors encountered!"))
