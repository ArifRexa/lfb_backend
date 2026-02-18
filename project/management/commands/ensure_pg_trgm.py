from django.core.management.base import BaseCommand, CommandError
from django.db import connections


class Command(BaseCommand):
    help = "Ensure PostgreSQL pg_trgm extension exists in the selected database."

    def add_arguments(self, parser):
        parser.add_argument(
            "--database",
            default="default",
            help="Database alias from Django settings (default: default).",
        )

    def handle(self, *args, **options):
        database = options["database"]
        connection = connections[database]

        if connection.vendor != "postgresql":
            raise CommandError(
                f"Database '{database}' is not PostgreSQL (found: {connection.vendor})."
            )

        with connection.cursor() as cursor:
            cursor.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm;")
            cursor.execute(
                "SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'pg_trgm');"
            )
            exists = cursor.fetchone()[0]

        if exists:
            self.stdout.write(
                self.style.SUCCESS(f"pg_trgm is enabled on database '{database}'.")
            )
        else:
            raise CommandError(f"Failed to verify pg_trgm on database '{database}'.")
