from django.core.management.base import BaseCommand, CommandError
from django.db import connections


class Command(BaseCommand):
    help = (
        "Ensure PostgreSQL search prerequisites exist: pg_trgm extension plus "
        "Task search column/indexes used by TaskSearchFilter."
    )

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
            # 1) Extension required for trigram similarity/index operators.
            cursor.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm;")
            cursor.execute(
                "SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'pg_trgm');"
            )
            exists = cursor.fetchone()[0]

            # 2) Fallback schema setup for environments where this migration
            #    was not applied yet.
            cursor.execute(
                """
                ALTER TABLE project_task
                ADD COLUMN IF NOT EXISTS description_text text NOT NULL DEFAULT '';
                """
            )
            cursor.execute(
                """
                UPDATE project_task
                SET description_text = trim(
                    regexp_replace(COALESCE(description, ''), '<[^>]+>', ' ', 'g')
                )
                WHERE COALESCE(description_text, '') = '';
                """
            )

            # 3) Indexes used by FTS + typo-tolerant search.
            cursor.execute(
                """
                CREATE INDEX IF NOT EXISTS task_fts_gin_idx
                ON project_task
                USING gin (
                    (
                        setweight(to_tsvector('simple', COALESCE(name, '')), 'A') ||
                        setweight(to_tsvector('simple', COALESCE(description_text, '')), 'B')
                    )
                );
                """
            )
            cursor.execute(
                """
                CREATE INDEX IF NOT EXISTS task_name_trgm_idx
                ON project_task
                USING gin (name gin_trgm_ops);
                """
            )
            cursor.execute(
                """
                CREATE INDEX IF NOT EXISTS task_desc_trgm_idx
                ON project_task
                USING gin (description_text gin_trgm_ops);
                """
            )

        if exists:
            self.stdout.write(
                self.style.SUCCESS(
                    f"Search bootstrap completed on database '{database}'."
                )
            )
        else:
            raise CommandError(f"Failed to verify pg_trgm on database '{database}'.")
