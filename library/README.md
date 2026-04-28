# Library Module (`library`)

## Module purpose
This module manages generic file assets (documents/images/etc.) attached to arbitrary domain objects, enriches assets with AI-derived metadata, and exposes API/search flows for retrieval and discovery.

## What this module owns
- Asset storage domain:
  - `Asset` model with generic relation (`content_type` + `object_id`) to any app object.
  - `DesignAsset` proxy model and manager for design-only subsets.
- File organization logic:
  - Dynamic upload path construction by content object type (`project`, `bill`, `purchase_order.order`, email attachments).
- API endpoints:
  - CRUD/list for `assets` and `design-assets`.
  - AI/semantic search endpoint backed by Meilisearch.
  - Signed download URL generator for Backblaze B2-compatible storage.
- AI analysis/indexing pipeline:
  - File analysis (`library.ai.analyzer`) using `ai_agents.agents.analyze_document`.
  - Meilisearch indexing/search helpers.
- Async/background processing:
  - Celery tasks for per-asset analysis, batch analysis, and bulk reindex queueing.
- Maintenance commands:
  - Reindex assets.
  - Recreate Meilisearch index/settings.

## Main data flow
- Asset create/update:
  - Upload path is computed by `asset_upload_path(...)` based on linked object.
  - `post_save` signal on `Asset`/`DesignAsset` queues `analyze_asset_async.delay(asset_id)`.
- Async analysis:
  - Task loads asset, classifies file type, chooses analysis depth, runs AI document analysis, composes `FileData`, and indexes to Meilisearch.
  - Batch tasks can analyze many assets and index results in loop.
- Search/retrieval:
  - `GET /assets/ai-search` delegates to Meilisearch text/hybrid search or “similar documents” API.
  - Optional role behavior: client users are auto-filtered by `created_by_id = request.user.id`.
- Secure download URL generation:
  - `GET /assets/download-url` converts storage URL/key into a short-lived B2 authorized download URL.

## API endpoints and what each endpoint does
Router base endpoints:
- `/assets/` (`AssetViewSet`)
- `/design-assets/` (`DesignAssetViewSet`)

Asset endpoints:
- Standard `ModelViewSet` routes for CRUD/list/retrieve/update/delete on assets.
- `GET /assets/ai-search`
  - Parameters include `search`, `limit`, `offset`, `enable_ai_search`, `asset_type`, `file_type`, `show_similar`, `similar_for_id`.
  - `show_similar=true` path uses “similar documents” lookup; otherwise standard/hybrid search.
- `GET /assets/download-url?url=<storage_path_or_url>`
  - Returns signed URL (1-hour token) using B2 authorization.
  - Requires env vars for bucket/key configuration.

Design asset endpoints:
- Standard `ModelViewSet` routes on design-only proxy queryset.

## Important models and relationships
- `Asset` (`ModelMixin`-based)
  - `file`, `tags` (Postgres `ArrayField`), `file_type`, `asset_type`, `details`.
  - Generic relation fields:
    - `content_type` (FK `django.contrib.contenttypes.ContentType`)
    - `object_id`
    - `content_object` (`GenericForeignKey`)
  - Index on `(content_type, object_id)` for reverse lookups.
- `DesignAsset`
  - Proxy of `Asset`; manager enforces `asset_type=design`.
  - `save()` defaults type to design when absent.
- Cross-app relationships are implicit via generic foreign keys; this module is intentionally reusable across project/billing/purchase-order/etc.

## Background jobs / async processing
- Celery tasks:
  - `library.analyze_asset` (`analyze_asset_async`): analyze one asset and index.
  - `library.reindex_all_assets`: queue per-asset analyze tasks for all active assets (optional asset-type filter).
  - `library.analyze_asset_batch`: analyze/index a supplied list of asset IDs in one task.
- Signal-triggered processing:
  - Every `Asset`/`DesignAsset` save triggers async analysis task queueing.

## External integrations and dependencies
- AI analysis:
  - `ai_agents.agents.analyze_document`.
- Search/index:
  - `meilisearch` client and index `library_assets`.
  - Optional hybrid semantic search with OpenAI embedder settings in Meilisearch.
- File/type tooling:
  - `python-magic` for MIME detection.
- Storage signed-download integration:
  - `b2sdk` for Backblaze B2 URL/token generation.
- Framework dependencies:
  - Django contenttypes, DRF viewsets/parsers/filtering, Celery.
  - PostgreSQL required for `ArrayField`.

## Important settings, env vars, or operational assumptions
- Meilisearch/indexing assumptions:
  - `MEILISEARCH_URL` (default `http://localhost:7700`)
  - `MEILI_MASTER_KEY`
  - `OPENAI_API_KEY` (for Meilisearch embedder config)
- Download URL endpoint requires:
  - `AWS_STORAGE_BUCKET_NAME`
  - `AWS_ACCESS_KEY_ID`
  - `AWS_SECRET_ACCESS_KEY`
  - (Used as B2 credentials in current implementation.)
- Celery workers must run for automatic post-save analysis/indexing.
- Postgres is required due to `ArrayField` on `Asset.tags`.

## Known caveats, edge cases, and design notes
- Potential `details` save bug:
  - `analyze_asset_async` checks `if asset.details and not asset.details.strip():` before saving `details`; this condition is contradictory for empty strings and may skip intended persistence.
- Signal fan-out behavior:
  - Any asset save queues analysis again; repeated updates can trigger repeated indexing.
- Search client initialization:
  - Meilisearch client init errors are caught at import and can leave `client=None`; downstream calls assume client availability (inferred risk outside command paths).
- Role filter behavior in `ai-search`:
  - Client role auto-restricts by `created_by_id`; non-client roles are unrestricted unless filters supplied.
- Command note mismatch:
  - `reindex_assets` command output references `check_meilisearch` command, which is not present in this module (inferred stale message).
- Object-type routing in upload paths:
  - Purchase order detection relies on model name `order` + app label `purchase_order`; non-standard objects fall back to default `assets/` path.

## Daily maintenance note
- Review and refresh this README regularly.
- We run a nightly script to help keep package/app READMEs updated, but this file must still be validated against real code whenever asset analysis, indexing, storage, or search behavior changes.
