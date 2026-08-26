"""
Celery tasks for library asset processing.

These tasks handle async file analysis and Meilisearch indexing.
"""
from celery import shared_task
from django.apps import apps

from library.ai import analyze_asset_file
from library.ai.meilisearch import add_or_update_document
from ai_agents.observability.celery_trace import trace_celery_llm_task


@shared_task(
    name='library.analyze_asset',
    bind=True,
    max_retries=3,
    default_retry_delay=60,
)
@trace_celery_llm_task("celery_analyze_asset", "document_analysis")
def analyze_asset_async(self, asset_id: int):
    """
    Analyze an asset asynchronously and index to Meilisearch.

    This task is triggered automatically on asset save via Django signals.
    It can also be triggered manually for re-analysis.

    Args:
        asset_id: ID of the Asset to analyze

    Returns:
        dict with analysis results

    Usage:
        from library.tasks import analyze_asset_async
        analyze_asset_async.delay(asset_id=123)
    """
    try:
        # Get Asset model
        Asset = apps.get_model('library', 'Asset')

        # Get asset
        try:
            asset = Asset.objects.get(id=asset_id)
        except Asset.DoesNotExist:
            return {
                'success': False,
                'error': f'Asset {asset_id} not found'
            }

        # Analyze asset
        print(f"Starting analysis for asset {asset_id}: {asset.file.name}")
        file_data = analyze_asset_file(asset)

        # Save details back to asset if not already saved
        if asset.details and not asset.details.strip():
            # Details were set during analysis, save them
            asset.save(update_fields=['details'])

        # Index to Meilisearch
        print(f"Indexing asset {asset_id} to Meilisearch...")
        meili_result = add_or_update_document(file_data)

        print(f"Analysis complete for asset {asset_id}")
        return {
            'success': True,
            'asset_id': asset_id,
            'file_data': file_data.model_dump(),
            'meilisearch_result': str(meili_result)
        }

    except Exception as e:
        print(f"Error analyzing asset {asset_id}: {e}")

        # Retry on failure
        try:
            raise self.retry(exc=e)
        except self.MaxRetriesExceededError:
            return {
                'success': False,
                'error': str(e),
                'asset_id': asset_id
            }


@shared_task(name='library.reindex_all_assets')
def reindex_all_assets(batch_size: int = 10, asset_type: str = None):
    """
    Reindex all assets to Meilisearch.

    This is a maintenance task for:
    - Initial migration
    - Re-indexing after Meilisearch changes
    - Updating analysis with new models

    Args:
        batch_size: Number of assets to process in parallel
        asset_type: Optional asset type filter

    Usage:
        from library.tasks import reindex_all_assets
        reindex_all_assets.delay()
    """
    Asset = apps.get_model('library', 'Asset')

    # Get assets to reindex
    queryset = Asset.objects.filter(is_active=True)
    if asset_type:
        queryset = queryset.filter(asset_type=asset_type)

    total = queryset.count()
    print(f"Reindexing {total} assets...")

    # Process in batches
    processed = 0
    failed = 0

    for asset in queryset.iterator(chunk_size=batch_size):
        try:
            # Queue analysis task
            analyze_asset_async.delay(asset.id)
            processed += 1

            if processed % 100 == 0:
                print(f"Queued {processed}/{total} assets...")

        except Exception as e:
            print(f"Error queueing asset {asset.id}: {e}")
            failed += 1

    print(f"Reindexing complete: {processed} queued, {failed} failed")
    return {
        'total': total,
        'queued': processed,
        'failed': failed
    }


@shared_task(name='library.analyze_asset_batch')
@trace_celery_llm_task("celery_analyze_asset_batch", "document_analysis")
def analyze_asset_batch_task(asset_ids: list[int]):
    """
    Analyze multiple assets in a single task.

    More efficient than individual tasks for bulk operations.

    Args:
        asset_ids: List of asset IDs to analyze

    Usage:
        from library.tasks import analyze_asset_batch_task
        analyze_asset_batch_task.delay([1, 2, 3, 4, 5])
    """
    from library.ai import analyze_asset_batch

    Asset = apps.get_model('library', 'Asset')

    # Get assets
    assets = Asset.objects.filter(id__in=asset_ids)

    if not assets.exists():
        return {
            'success': False,
            'error': 'No assets found'
        }

    # Analyze in batch
    print(f"Batch analyzing {assets.count()} assets...")
    file_data_list = analyze_asset_batch(list(assets))

    # Index all to Meilisearch
    from library.ai.meilisearch import add_or_update_document

    indexed = 0
    for file_data in file_data_list:
        try:
            add_or_update_document(file_data)
            indexed += 1
        except Exception as e:
            print(f"Error indexing asset {file_data.id}: {e}")

    print(f"Batch analysis complete: {indexed}/{len(file_data_list)} indexed")
    return {
        'success': True,
        'analyzed': len(file_data_list),
        'indexed': indexed
    }
