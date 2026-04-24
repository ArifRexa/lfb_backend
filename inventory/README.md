# `inventory` package

The inventory package is the source of truth for **what stock we have, where
it sits, and how it moves**. It keeps internal records aligned with what’s
actually on shelves and, when a client uses Shopify, keeps Shopify in sync
both ways.

## What this app is for

This app answers questions like:
- Which products and variants does a client own?
- How many of each are currently on hand, broken down by physical location?
- What changed — was it a received shipment, a sent shipment, or a manual
  adjustment — and who did it?
- Are we running low on anything, and what should we reorder?
- Is the Shopify store still in sync with our system?

## What it actually does today

- **Product catalog**: stores products and their variants (parent/child),
  with SKU, brand, category, colors, unit cost/price, supplier, storefront
  URL, and optional low-stock alert threshold.
- **Multi-location stock**: tracks quantity per product per physical location
  (warehouses, shelves, etc.) rather than a single global count.
- **Stock movements**: every quantity change is recorded as a movement
  (adjustment, received shipment, sent shipment) with before/after quantities,
  source (Shopify, email, form, system, manual, other), optional note, and
  the staff member responsible.
- **Low-stock detection**: products with an alert threshold trigger
  notifications and auto-create restock tasks for production leads.
- **Reorder service** (`ReorderService`): scans all products against their
  thresholds, creates restock alerts, generates per-product reorder
  recommendations, and produces store-level reorder email payloads
  (currently shaped for Hattie B’s stores).
- **Scheduled checks**: a Celery task runs a daily stock sweep and creates
  restock alerts for anything below threshold.
- **Shopify two-way sync**:
  - Pulls products and variants from a client’s Shopify store on demand.
  - Registers a Shopify inventory-level webhook so changes in Shopify flow
    back into our system.
  - Pushes local quantity changes back to Shopify whenever inventory moves.
- **Vendor catalog import**: management command pulls a vendor catalog into
  the product table so we can quote/reorder against it.
- **APIs** (`/inventory/…`):
  - Products: list, mini list, variants, brands, categories, summary, load
    product data from a storefront URL, sync client Shopify inventory,
    low-stock report, reorder recommendations, manual stock-check trigger.
  - Inventory locations: list, plus Shopify/LFB location lookups and a
    cached Shopify locations endpoint.
  - Stock movements: list and create.
  - Shopify inventory webhook endpoint.
  - Store reorder generator endpoint (for reorder emails).

## Where we are right now

- Core catalog, multi-location stock, and stock movements are **in place and
  in active use**. All quantity changes flow through stock movements so the
  history is auditable.
- Shopify sync is **functional** for pulling products/variants, registering
  webhooks, and pushing quantity changes. Individual client stores are opted
  in via the `is_shopify_inventory` + `shopify_store_code` flags on the user.
- The **reorder service and low-stock alerts** are implemented and usable via
  API and via the nightly Celery task.
- Store-level **reorder email generation** is live for Hattie B’s stores;
  email delivery itself is still a TODO — right now the endpoint/task
  returns the structured payload and logs it.
- InventoryLocation writes go through a manager that **also pushes quantity
  changes to Shopify** when the client’s store is configured.
- A default “Unassigned” location is auto-created after migrations so stock
  always has somewhere to live.

## What it connects to

- **`user` / `client`** — products and inventory belong to `ClientUser`s; the
  client’s Shopify flags control whether sync is active.
- **`purchase_order`** — products reference a vendor/supplier and feed the
  reorder flow; purchase-order integrations (e.g., S&S Activewear) help
  hydrate product data from URLs.
- **`project`** — low-stock detection creates restock `Task`s for production
  leads.
- **`notification`** — low-stock alerts and restock notifications are pushed
  through the notification system.
- **`inventory.integration.shopify`** — the dedicated adapter that wraps
  Shopify’s Admin API for product/variant/inventory sync and webhooks.

## What’s next / open threads

- Wire `generate_store_reorder_email_task` into the actual email sender
  (through `integration.services.gmail` or notifications) — currently it
  stops at the payload.
- Replace the parent-product `quantity` field with the already-present
  aggregated computation across variants/locations in every code path that
  still reads it directly.
- Add StockMovement-driven **velocity** (units/day) to reorder
  recommendations instead of only using threshold + lead time.
- Expand vendor integrations beyond S&S Activewear for URL-based product
  hydration.
- Review the `location_qty_mismatch` annotation findings periodically to
  surface products where `quantity` drifted from summed location quantities.

<!-- AUTO:START -->
## Recent Changes (Last 24 Hours)
- No file changes in this package during the last 24 hours.

Last updated: 2026-04-24
<!-- AUTO:END -->
