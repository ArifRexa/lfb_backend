"""
Management command to rebuild the vault Meilisearch index.

Usage:
    uv run python manage.py vault_reindex
    uv run python manage.py vault_reindex --async
"""
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Drop and rebuild the Bravo vault Meilisearch index from disk."

    def add_arguments(self, parser):
        parser.add_argument(
            "--async",
            action="store_true",
            dest="run_async",
            help="Queue the reindex via Celery instead of running inline",
        )

    def handle(self, *args, run_async: bool = False, **options):
        from ai_agents.vault.tasks import reindex_vault

        if run_async:
            result = reindex_vault.delay()
            self.stdout.write(self.style.SUCCESS(f"Queued reindex task: {result.id}"))
            return

        # Inline run — useful in dev so you see errors immediately.
        result = reindex_vault.apply().get()
        if result.get("status") == "ok":
            self.stdout.write(
                self.style.SUCCESS(
                    f"Indexed {result['indexed']} notes into '{result['index']}'"
                )
            )
        else:
            self.stderr.write(self.style.ERROR(f"Reindex failed: {result}"))
