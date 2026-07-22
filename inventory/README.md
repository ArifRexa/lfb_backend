# Inventory Module (`inventory`)

## Module purpose

`inventory` manages product catalog structure (parent product + variants), per-location stock, and auditable stock movement history.  
It also handles Shopify inventory synchronization (pull + webhook-driven updates + outbound quantity push) for clients that enable Shopify inventory integration.

## What this module owns

- Product and variant domain (`Product`) with vendor/client linkage and alert thresholds.
- Physical stock location domain (`Location`, `InventoryLocation`).
- Stock movement domain (`StockMovement`) as the canonical write path for quantity changes.
- Inventory API surface (products, variants, locations, stock movements, webhook endpoint).
- Shopify integration adapter (`inventory.integration.shopify`) and sync orchestration.
- Reorder logic (`ReorderService`) for low-stock scans and reorder recommendations.
- Inventory management commands for Shopify sync/webhook registration and vendor CSV import.

## Main data flow

- Product creation/update goes through `ProductSerializer`; variants can be created/updated in the same payload.
- Quantity mutations are modeled as `StockMovement` entries with optional `location_changes`.  
  `StockMovement.save()` computes location updates, applies creates/updates/deletes on `InventoryLocation`, and updates product-level cache fields.
- Product quantity is derived dynamically from `InventoryLocation` totals (variant-level for child SKUs, summed variant totals for parent products).
- For Shopify-enabled clients, product create/update and location quantity changes can trigger Shopify writes via `sync_with_shopify` and `set_inventory_quantities`.
- Low-stock checks (`ReorderService.check_all_stock_levels`) produce alert payloads; alerts can become `Task` + `Notification` records.
- Shopify webhook (`inventory_levels/update`) pulls the changed product by inventory item ID, then upserts parent/variant/location data locally.

## API endpoints and what each endpoint does

Base routes are under this app’s router (`products`, `locations`, `stock-movements`) plus explicit paths.

- `GET /products/`: list parent products only (`parent is null`).
- `POST /products/`: create product with nested variants + initial stock movement data.
- `GET /products/list-mini/`: lightweight parent list with annotated `count_variant` and `total_quantity`.
- `GET /products/{id}/variants/`: list variants for one parent product.
- `GET /products/brands/`: distinct brand values (cached).
- `GET /products/categories/`: distinct category values (cached).
- `GET /products/summary/?client=<id>`: aggregate counts/quantities for a client.
- `GET /products/load-product-from-url/?product_url=...`: fetch product metadata from supported vendor URLs (currently S&S Activewear host check).
- `POST /products/sync-client-shopify-inventory/`: full Shopify pull sync for a client and webhook ensure.
- `GET /products/low_stock_report/`: returns low-stock alert payloads from `ReorderService`.
- `GET /products/{id}/reorder_recommendation/`: returns reorder recommendation for one product.
- `POST /products/trigger_stock_check/`: manually run low-stock scan and alert creation.
- `GET /locations/`: list inventory location rows (`InventoryLocation`).
- `GET|POST|PATCH|DELETE /locations/lfb-locations/`: list/manage physical `Location` records.
- `GET /locations/putaway-suggestions/?product=<id>&quantity=<n>`: ranked warehouse location suggestions for storing received stock (consolidation first, then dimensional fit and best-fit remaining capacity).
- `GET /locations/shopify-locations/?store_code=...`: cached Shopify location list.
- `GET /stock-movements/`: list stock movement history.
- `POST /stock-movements/`: create stock movement; this is the intended write path for inventory quantity change.
- `POST /webhooks/shopify/inventory/`: Shopify inventory update webhook receiver.
- `POST /generate-store-reorder/`: returns store-level reorder payload for a client ID.

## Important models and relationships

- `Product`
  - Self-FK `parent` for variant hierarchy.
  - FK `client -> user.ClientUser`, FK `supplier -> purchase_order.Vendor`.
  - JSON `shopify_integration` stores Shopify identifiers/timestamps.
  - Computed `quantity` property aggregates `InventoryLocation` totals.
- `Location`
  - Unique physical location name and display ordering.
  - Optional physical capacity fields: `length`/`width`/`height` (inches) and `max_weight` (lbs), used by the putaway suggestion service (`inventory.services.putaway`).
  - `get_default_location()` ensures `"Unassigned"` fallback.
- `InventoryLocation`
  - FK `product`, FK `location`, optional FK `client`.
  - Unique together on `(product, location, client)`.
  - Optional Shopify location metadata in `shopify_integration`.
- `StockMovement`
  - FK `product`, FK `staff -> user.User`.
  - Stores `quantity_before`, `quantity_delta`, `quantity_after`, type/source/note/timestamp.
  - Applies location-level adjustments and enforces non-negative stock per location.

## Background jobs / async processing

- `sync_with_shopify` Celery task:
  - Sends product + variant + inventory payload to Shopify (`productSet` mutation).
  - Persists returned Shopify IDs back into `Product.shopify_integration`.
- `check_stock_levels_task` Celery task:
  - Runs low-stock scan and creates restock alerts/tasks.
- `generate_store_reorder_email_task` Celery task:
  - Builds store reorder payload for a client; currently logs/returns data (email send is TODO).

## External integrations and dependencies

- Shopify Admin API (GraphQL + limited REST) via `httpx`.
- Pydantic models for Shopify payload validation and normalization.
- `notification` app (`Notification.add_notification`) for low-stock alerts.
- `project` app (`Task`) for auto-created restock tasks.
- `purchase_order` app (`Vendor`, S&S integration for URL product lookup).
- Celery for async sync and scheduled stock checks.
- Django cache for Shopify access token and location caching.

## Important settings, env vars, or operational assumptions

- Shopify configuration relies on env vars such as:
  - `SHOPIFY_APP_CLIENT_ID`
  - `SHOPIFY_APP_SECRET_KEY`
  - `SHOPIFY_APP_INVENTORY_CALLBACK_BASEURL` (used to derive webhook callback URL)
  - optional `SHOPIFY_ACCESS_TOKEN` or store-specific token envs for commands
- Client-level flags gate Shopify behavior:
  - `ClientUser.is_shopify_inventory`
  - `ClientUser.shopify_store_code`
- Celery worker/beat availability changes behavior:
  - serializer calls async task if Celery is running, else runs sync fallback inline.
- App assumes PostgreSQL features (`ArrayField`) for product color storage.

## Known caveats, edge cases, and design notes

- Inferred from code: `register_shopify_webhooks` imports `stores` from `inventory.integration.shopify`, but that symbol is not defined there; command likely fails unless code is updated.
- Inferred from code: legacy tests reference removed enum names (`StockMovement.MovementTypeChoices.SHIPMENT`, `SourceChoices` on model class) and can fail if executed without fixes.
- `InventoryLocationManager.bulk_update()` ignores `update_shopify` args and does not push Shopify quantity updates on bulk updates; outbound sync is mainly on bulk create path and explicit Shopify sync calls.
- `ProductFilterSet.is_low_stock` filters against `total_quantity`, which is only annotated on specific list query paths (for example `list-mini`), so behavior can vary by endpoint/queryset.
- Webhook endpoint accepts unauthenticated POST and does not validate Shopify HMAC signature; trust is based on endpoint secrecy/network assumptions.
- `_execute_graphql()` currently prints raw Shopify payloads, which may leak verbose API data into logs/stdout.
- `StockMovement.get_location_adjustment_entities()` computes `to_delete_inventory_locations` but manager `bulk_create()` path does not delete those rows; deletion occurs only in model `save()` flow.

## Daily maintenance note

This README should be reviewed and refreshed regularly.  
An automated script runs nightly to help keep package/app README files updated, but this document must still be validated against real code whenever major logic or integration behavior changes.
