# Quoting Module (`quoting`)

## Module purpose
This module owns quote pricing and quote lifecycle management. It stores pricing formulas (`PricingRule`), quote documents (`Quote` + line models), exposes REST APIs for quote CRUD and workflow transitions, and converts approved quotes into downstream client/purchase orders.

## What this module owns
- Pricing configuration:
  - `PricingRule` for category-based pricing formulas and optional one-time fees.
  - `ShippingMarkupRule` for shipping markup (`actual_cost * (1 + percentage) + flat_fee`).
- Quote domain:
  - `Quote` header (client/project/preparer, totals, status lifecycle, versioning, conversion link).
  - `QuoteLineItem` product lines with component costs and calculated client pricing.
  - `QuoteServiceLine` service lines with markup from vendor rate to client rate.
- API surface:
  - `QuoteViewSet`, `QuoteLineItemViewSet`, `QuoteServiceLineViewSet`, `PricingRuleViewSet`, `ShippingMarkupRuleViewSet`.
- Async housekeeping:
  - Celery task `quoting.tasks.expire_old_quotes`.
- Admin configuration for quote editing and rule management.

## Main data flow
- Create/update quote via `QuoteSerializer`:
  - Accepts nested `line_items_data` and `service_lines_data`.
  - Replaces all existing nested rows on update when those arrays are provided.
  - Recalculates quote totals after nested writes.
- Line-level pricing:
  - `QuoteLineItem.save()` calls `calculate_price()`.
  - Pricing rule auto-selected by `category` if `pricing_rule` is not provided.
  - `assembled_cost` uses only `pricing_rule.cost_components` (or all provided components as fallback).
  - `client_unit_price` comes from override or `PricingRule.calculate_unit_price(...)`.
  - `line_total = (client_unit_price * quantity) + one_time_fee_total`.
- Quote totals:
  - `Quote.recalculate_totals()` sums `line_items.line_total + service_lines.line_total`.
  - `tax_amount = subtotal * tax_rate`.
  - `total = subtotal + shipping_estimate + tax_amount`.
- Status workflow:
  - Common path: `draft/pending_review -> sent -> approved -> converted`.
  - Other statuses: `revision_requested`, `rejected`, `expired`.
  - Timestamp fields (`sent_at`, `approved_at`, etc.) are set when status changes.

## API endpoints and what each endpoint does
Base router registrations (module-local):  
- `/quotes/`
- `/quote-line-items/`
- `/quote-service-lines/`
- `/pricing-rules/`
- `/shipping-markup-rules/`

Quote endpoints (`QuoteViewSet`):
- `GET /quotes/`: list quotes with nested line/service data (`QuoteListSerializer`).
- `POST /quotes/`: create quote (supports nested line/service create arrays).
- `GET /quotes/{id}/`: quote detail (`QuoteSerializer`).
- `PATCH/PUT /quotes/{id}/`: update quote fields and optionally replace nested line/service rows.
- `DELETE /quotes/{id}/`: delete quote.
- `POST /quotes/{id}/send_to_client/`:
  - Allowed only from `draft` or `pending_review`; sets status `sent`.
- `POST /quotes/{id}/approve/`:
  - Allowed only from `sent`; sets status `approved`.
- `POST /quotes/{id}/reject/`: sets status `rejected`.
- `POST /quotes/{id}/request_revision/`: sets status `revision_requested`.
- `POST /quotes/{id}/create_revision/`:
  - Clones quote header + line/service rows into a new `draft` with `version + 1` and `parent_quote`.
- `POST /quotes/{id}/convert_to_order/`:
  - Calls `QuoteConverter.convert_to_order`.
  - Requires quote status `approved`.
  - If `project` is null, auto-creates a Project (name from quote title, client from quote) then converts.
  - Returns quote code, client order id, and purchase order ids.
- `POST /quotes/calculate_price/`:
  - Pricing preview only; no persistence.
  - Uses first active `PricingRule` for category.
- `POST /quotes/calculate_shipping/`:
  - Shipping markup preview only; no persistence.

Quote line item endpoints (`QuoteLineItemViewSet`):
- Full CRUD at `/quote-line-items/`.
- Filter by `quote`.
- On create/update/delete, parent quote totals are recalculated.

Quote service line endpoints (`QuoteServiceLineViewSet`):
- Full CRUD at `/quote-service-lines/`.
- Filter by `quote`.
- On create/update/delete, parent quote totals are recalculated.

Pricing/shipping rule endpoints:
- `/pricing-rules/`: CRUD over active pricing rules only (`queryset = is_active=True`).
- `/shipping-markup-rules/`: CRUD over all shipping markup rules.

## Important models and relationships
- `Quote`
  - FK: `client -> user.User` (limited to role `client`), `project -> project.Project`, `prepared_by -> user.User`, `ship_to_address -> user.Address`.
  - Optional conversion link: `converted_order -> client.Order`.
  - Revisioning: `parent_quote` self-reference + reverse `revisions`.
  - Reverse children: `line_items`, `service_lines`.
- `QuoteLineItem`
  - FK: `quote`, optional `product -> inventory.Product`, optional `vendor -> purchase_order.Vendor`, optional `pricing_rule`.
  - Stores raw cost components and derived pricing/totals.
- `QuoteServiceLine`
  - FK: `quote`, optional `vendor_service -> purchase_order.VendorService`.
  - Stores vendor rate, markup method/value, computed client rate and total.
- `PricingRule`
  - `category` is unique and matched against line item `category`.
  - Uses `cost_components` array + `margin_type`/`margin_value`.
  - Supports optional `price_min/max`, `one_time_fees`, and `vendor_setup_fees` JSON.
- `ShippingMarkupRule`
  - Global shipping markup configuration; first active rule is used in preview endpoint.

## Background jobs / async processing
- Celery task: `quoting.tasks.expire_old_quotes`.
- Intended schedule: daily at midnight (per task docstring; scheduler config lives outside this module).
- Behavior:
  - Bulk updates quotes where `status='sent'` and `expiry_date < today` to `status='expired'`.
  - Logs expired count.
- Important side effect:
  - Uses `QuerySet.update(...)`, so `Quote.save()` is bypassed and `expired_at` is not tracked (no such field exists anyway, unlike other statuses).

## External integrations and dependencies
- Depends on these apps/models:
  - `user` (`User`, `Address`)
  - `project` (`Project`)
  - `inventory` (`Product`)
  - `purchase_order` (`Vendor`, `VendorService`, plus conversion targets)
  - `client` (`Order`, `OrderItem`) during conversion
- Framework/library dependencies:
  - Django ORM + admin
  - Django REST Framework + `DjangoFilterBackend`, search, ordering
  - `drf-spectacular` for schema metadata
  - Celery for async quote expiry
  - PostgreSQL `ArrayField` in `PricingRule.cost_components`

## Important settings, env vars, or operational assumptions
- No quoting-specific env vars are referenced directly in this module.
- Operational assumptions inferred from code:
  - PostgreSQL is required (because of `ArrayField`).
  - Celery beat/worker must be running for automatic quote expiry.
  - URL prefixing/auth/permissions are configured at project level (not set in this module’s viewsets).
  - Seed migration `0002_seed_pricing_rules` provides initial pricing/shipping defaults.

## Known caveats, edge cases, and design notes
- Status transition enforcement is partial:
  - `send_to_client` and `approve` validate current status.
  - `reject` and `request_revision` do not validate source state.
  - Direct `PATCH` to `status` via serializer is possible (no serializer-level transition guard).
- Quote code generation risk:
  - `Quote.generate_code()` uses `max(id) + 1`; concurrent creates can race before DB uniqueness resolves.
- Nested update behavior:
  - Updating quote with `line_items_data` or `service_lines_data` deletes all existing rows and recreates them (IDs/history not preserved).
- Pricing preview mismatch:
  - `/quotes/calculate_price/` computes displayed `assembled_cost` as sum of all non-zero provided components, while persisted line item calculation can restrict to rule `cost_components`.
- Conversion grouping behavior:
  - Quote lines without vendor are skipped for PO creation (client order items are still created).
  - Service lines without `vendor_service`/vendor are skipped.
- Inferred dead/legacy code warning:
  - `services/pricing_engine.py` contains `PricingEngine`/`QuoteBuilder` logic referencing fields (`markup_method`, `markup_value`, `vendor_unit_cost`, `baseline_unit_cost`) that are not present on current `PricingRule`/`QuoteLineItem` models.
  - `QuoteConverter` in this file is actively used by API conversion endpoint; other classes may be legacy or partially stale.

## Daily maintenance note
- Review and refresh this README regularly as quote logic evolves.
- A nightly script helps keep package/app READMEs updated, but this document must still be validated against real code whenever pricing rules, conversion flow, or status logic changes.
