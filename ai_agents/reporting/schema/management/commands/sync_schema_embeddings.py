from django.core.management.base import BaseCommand

from ai_agents.reporting.schema.sync import SchemaEmbeddingSyncService


class Command(BaseCommand):
    help = "Sync schema embeddings for all reporting tables (incremental by default)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--force",
            action="store_true",
            help="Re-embed all tables even if content has not changed.",
        )

    def handle(self, *args, **options):
        force = options["force"]
        if force:
            self.stdout.write("Force mode — re-embedding all tables.")

        result = SchemaEmbeddingSyncService().sync(force=force)

        self.stdout.write(
            self.style.SUCCESS(
                f"Schema sync complete: "
                f"{result['created']} created, "
                f"{result['updated']} updated, "
                f"{result['skipped']} skipped."
            )
        )
