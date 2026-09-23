# Inventory Module (`inventory`)

## Module purpose

`inventory` manages product catalog structure (parent product + variants) and per-location stock.  
It also handles Shopify inventory synchronization (pull + webhook-driven updates + outbound quantity push) for clients that enable Shopify inventory integration.

## What this module owns

- Product and variant domain (`Product`) with vendor/client linkage and alert thresholds.
- Physical stock location domain (`Location`, `InventoryLocation`).
- Inventory API surface (products, variants, locations, webhook endpoint).
- Shopify integration adapter (`inventory.integration.shopify`) and sync orchestration.
- Reorder logic (`ReorderService`) for low-stock scans and reorder recommendations.
- Inventory management commands for Shopify sync/webhook registration and vendor CSV import.

## Main data flow

- Product creation/update goes through `ProductSerializer`; variants can be created/updated in the same payload.
- Quantity mutations write `InventoryLocation` rows (nested `inventory_locations` on product/variant upserts, or `add_on_hand` / `set_on_hand` helpers). Omitted locations are left in place.
- Product quantity is derived dynamically from `InventoryLocation` totals (variant-level for child SKUs, summed variant totals for parent products). `InventoryLocation.save()` / bulk helpers call `recompute_product_reserved`, which refreshes `Product.total_quantity`.
- For Shopify-enabled clients, location quantity changes can trigger Shopify writes via `set_inventory_quantities`.
- Low-stock checks (`ReorderService.check_all_stock_levels`) produce alert payloads; alerts can become `Task` + `Notification` records.
- Shopify webhook (`inventory_levels/update`) pulls the changed product by inventory item ID, then upserts parent/variant/location data locally.

## API endpoints and what each endpoint does

Base routes are under this app’s router (`products`, `locations`) plus explicit paths.

- `GET /products/`: list parent products only (`parent is null`).
- `POST /products/`: create product with nested variants and optional `inventory_locations`.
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
  - On-hand writes go through `inventory.services.locations` (`add_on_hand` / `set_on_hand`) so reservation caches stay current.

## Background jobs / async processing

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
- App assumes PostgreSQL features (`ArrayField`) for product color storage.

## Known caveats, edge cases, and design notes

- Inferred from code: `register_shopify_webhooks` imports `stores` from `inventory.integration.shopify`, but that symbol is not defined there; command likely fails unless code is updated.
- `InventoryLocationManager.bulk_update()` ignores `update_shopify` args and does not push Shopify quantity updates on bulk updates; outbound sync is mainly on bulk create path and explicit Shopify sync calls.
- `ProductFilterSet.is_low_stock` filters against `total_quantity`, which is only annotated on specific list query paths (for example `list-mini`), so behavior can vary by endpoint/queryset.
- Webhook endpoint accepts unauthenticated POST and does not validate Shopify HMAC signature; trust is based on endpoint secrecy/network assumptions.
- `_execute_graphql()` currently prints raw Shopify payloads, which may leak verbose API data into logs/stdout.

## Daily maintenance note

This README should be reviewed and refreshed regularly.  
An automated script runs nightly to help keep package/app README files updated, but this document must still be validated against real code whenever major logic or integration behavior changes.
