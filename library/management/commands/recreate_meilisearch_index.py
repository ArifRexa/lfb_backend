"""
Django management command to recreate Meilisearch index.
This will delete and recreate the index with proper settings.

Usage:
    uv run python manage.py recreate_meilisearch_index
"""
from django.core.management.base import BaseCommand
from library.ai.meilisearch import client, collection_name, options


class Command(BaseCommand):
    help = 'Recreate Meilisearch index with correct primary key and settings'

    def handle(self, *args, **options):
        self.stdout.write(self.style.WARNING(f'Recreating index: {collection_name}\n'))

        try:
            # Step 1: Delete the existing index
            self.stdout.write('Step 1: Deleting existing index...')
            try:
                result = client.index(collection_name).delete()
                if hasattr(result, 'task_uid'):
                    client.wait_for_task(result.task_uid)
                self.stdout.write(self.style.SUCCESS('✅ Old index deleted'))
            except Exception as e:
                self.stdout.write(self.style.WARNING(f'⚠️  No existing index to delete or error: {e}'))

            # Step 2: Create new index with explicit primary key
            self.stdout.write('\nStep 2: Creating new index with primary key "id"...')
            result = client.create_index(
                collection_name,
                options={'primaryKey': 'id'}
            )
            if hasattr(result, 'task_uid'):
                client.wait_for_task(result.task_uid)
            self.stdout.write(self.style.SUCCESS('✅ New index created'))

            # Step 3: Update settings
            self.stdout.write('\nStep 3: Updating index settings...')
            self.stdout.write(f'   Filterable attributes: {options["filterableAttributes"]}')
            self.stdout.write(f'   Searchable attributes: {options["searchableAttributes"]}')

            result = client.index(collection_name).update_settings(options)
            if hasattr(result, 'task_uid'):
                client.wait_for_task(result.task_uid)
            self.stdout.write(self.style.SUCCESS('✅ Settings updated'))

            # Step 4: Verify
            self.stdout.write('\nStep 4: Verifying setup...')
            primary_key = client.index(collection_name).get_primary_key()
            self.stdout.write(f'   Primary key: {primary_key}')

            settings = client.index(collection_name).get_settings()
            self.stdout.write(f'   Filterable attributes: {settings["filterableAttributes"]}')

            self.stdout.write(self.style.SUCCESS('\n🎉 Success! Index recreated with correct settings.'))
            self.stdout.write('\n📝 Next steps:')
            self.stdout.write('   Run: uv run python manage.py reindex_assets')

        except Exception as e:
            self.stdout.write(self.style.ERROR(f'❌ Error: {e}'))
            import traceback
            traceback.print_exc()
