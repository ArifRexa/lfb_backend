"""
Django management command to reindex all assets to Meilisearch.

This command will queue all active assets for reindexing via Celery.
Each asset will be analyzed and indexed with updated metadata including created_by_id.

Usage:
    # Reindex all assets
    uv run python manage.py reindex_assets

    # Reindex specific asset type only
    uv run python manage.py reindex_assets --asset-type design

    # Process synchronously (useful for testing, slower)
    uv run python manage.py reindex_assets --sync

    # Specify batch size (for async mode)
    uv run python manage.py reindex_assets --batch-size 50
"""
from django.core.management.base import BaseCommand
from library.models import Asset
from library.tasks import analyze_asset_async
from library.ai import analyze_asset_file
from library.ai.meilisearch import add_or_update_document


class Command(BaseCommand):
    help = 'Reindex all assets to Meilisearch with updated metadata'

    def add_arguments(self, parser):
        parser.add_argument(
            '--asset-type',
            type=str,
            help='Only reindex assets of this type (e.g., "design")',
        )
        parser.add_argument(
            '--batch-size',
            type=int,
            default=10,
            help='Number of assets to process in parallel (async mode)',
        )
        parser.add_argument(
            '--sync',
            action='store_true',
            help='Process synchronously (slower but useful for testing)',
        )

    def handle(self, *args, **options):
        asset_type = options.get('asset_type')
        batch_size = options.get('batch_size')
        sync_mode = options.get('sync')

        self.stdout.write(self.style.WARNING('🔄 Starting asset reindexing...\n'))

        # Get assets to reindex
        queryset = Asset.objects.filter(is_active=True)
        if asset_type:
            queryset = queryset.filter(asset_type=asset_type)
            self.stdout.write(f'Filtering by asset_type: {asset_type}')

        total = queryset.count()
        self.stdout.write(f'Found {total} assets to reindex\n')

        if total == 0:
            self.stdout.write(self.style.WARNING('No assets to reindex'))
            return

        # Process assets
        processed = 0
        failed = 0

        if sync_mode:
            # Synchronous mode - process immediately
            self.stdout.write(self.style.WARNING('Running in SYNC mode (slower)...\n'))

            for asset in queryset.iterator(chunk_size=batch_size):
                try:
                    self.stdout.write(f'Processing asset {asset.id}: {asset.file.name}')

                    # Analyze and index
                    file_data = analyze_asset_file(asset)
                    add_or_update_document(file_data)

                    processed += 1
                    self.stdout.write(self.style.SUCCESS(f'  ✅ Indexed'))

                    if processed % 10 == 0:
                        self.stdout.write(f'\nProgress: {processed}/{total} assets processed\n')

                except Exception as e:
                    self.stdout.write(self.style.ERROR(f'  ❌ Error: {e}'))
                    failed += 1

        else:
            # Async mode - queue Celery tasks
            self.stdout.write(self.style.WARNING('Running in ASYNC mode (faster)...\n'))

            for asset in queryset.iterator(chunk_size=batch_size):
                try:
                    # Queue analysis task
                    analyze_asset_async.delay(asset.id)
                    processed += 1

                    if processed % 100 == 0:
                        self.stdout.write(f'Queued {processed}/{total} assets...')

                except Exception as e:
                    self.stdout.write(self.style.ERROR(f'Error queueing asset {asset.id}: {e}'))
                    failed += 1

        # Summary
        self.stdout.write(self.style.SUCCESS(f'\n🎉 Reindexing complete!'))
        self.stdout.write(f'   Total: {total}')
        self.stdout.write(f'   Processed/Queued: {processed}')
        self.stdout.write(f'   Failed: {failed}')

        if not sync_mode:
            self.stdout.write(self.style.WARNING('\n⏳ Assets are being processed by Celery workers.'))
            self.stdout.write('   Check progress with: uv run python manage.py check_meilisearch')
