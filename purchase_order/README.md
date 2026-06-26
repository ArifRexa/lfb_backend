# Purchase Order Module (`purchase_order`)

## Module purpose
This module manages procurement-side purchase orders (POs), vendor catalog/service pricing, receipt workflows, and invoice-to-PO matching. It is the operational bridge between customer orders/projects and vendor fulfillment.

## What this module owns
- Vendor domain:
  - `Vendor`, `VendorService`, `VendorServicePricing`, `PricingGroup`.
  - Optional vendor integration function paths (`path_place_order`, `path_cancel_order`).
- Purchase order domain:
  - `Order` (PO header, shipping/logistics fields, status tracking).
  - `OrderItem` (procured products + received quantity tracking).
  - `OrderVendorService` (vendor-side services linked to PO, project, and optional client order item).
- API surface for:
  - PO CRUD + shipment receipt + export + prepopulation + invoice matching endpoints.
  - Vendor / vendor service / pricing group CRUD.
- AI-assisted invoice processing:
  - raw extraction endpoint and PO-matching endpoint.
- Operational command:
  - `load_bluff_city_pricing` for seeding/upserting vendor service pricing data.

## Main data flow
- PO creation/update (`OrderSerializer`):
  - Accepts nested `items` and `vendor_services`.
  - Uses upsert-by-id behavior for both children:
    - existing IDs are updated,
    - missing IDs are created,
    - stale existing records not present in payload are deleted.
- PO status handling (`Order.save()`):
  - On status change, if a method `on_status_<status>` exists, it is executed after save.
  - Currently implemented hook: `on_status_placed()` resolves and calls vendor integration function from `vendor.path_place_order`.
- Receiving shipments:
  - `receive_shipment` action processes stock movement payload and updates `OrderItem.received_quantity`.
  - Uses inventory stock movements with `movement_type=SHIPMENT_IN` and bulk updates order items.
- Invoice workflows:
  - `extract-invoice/` endpoint returns structured invoice JSON from PDF.
  - `orders/extract-and-match-invoice/` extracts invoice, finds PO, matches invoice lines to PO items/services, and returns nested order data with match metadata.
- Export:
  - `orders/export/xlsx/` annotates item/service totals and exports selected columns.

## API endpoints and what each endpoint does
Base router registrations (module-local):
- `/orders/`
- `/vendors/`
- `/vendor-services/`
- `/pricing-groups/`

Additional path endpoint:
- `POST /extract-invoice/`

Order endpoints (`OrderViewSet`):
- `GET /orders/`, `POST /orders/`, `GET /orders/{id}/`, `PATCH/PUT /orders/{id}/`, `DELETE /orders/{id}/`
  - CRUD for PO headers + nested `items` and `vendor_services`.
- `POST /orders/receive-shipment/`
  - Expects `purchase_order`, `staff`, and `stock_movements`.
  - Creates stock movement records and increments matching `OrderItem.received_quantity`.
- `GET /orders/generate-code/`
  - Returns next sequential PO code (`max(code) + 1`).
- `GET /orders/prepopulate/?task_id=<id>`
  - Builds PO draft data from a `project.Task` + linked customer order/project context.
  - Includes suggested vendor, due date, shipping hints, and order item prefill.
- `POST /orders/extract-and-match-invoice/` (multipart PDF)
  - Extracts invoice data using AI and matches lines against PO items/services.
  - Returns serialized PO with nested `invoice_match` details and `invoice_metadata`.
- `GET /orders/vendor-service-items/`
  - Paginated list of `OrderVendorService`, filterable (notably by `project`).
- `GET /orders/export/xlsx`
  - Spreadsheet export with computed item/service totals.

Vendor endpoints:
- `vendors`: standard CRUD/search/filter on `Vendor`.
- `vendor-services`: standard CRUD for `VendorService` with nested pricing upsert.
- `pricing-groups`: CRUD for pricing group taxonomy.

Standalone invoice extraction endpoint:
- `POST /extract-invoice/` (multipart PDF)
  - Extract-only flow using AI extraction service (no PO matching).

## Important models and relationships
- `Order` (PO)
  - FK: `vendor -> purchase_order.Vendor`
  - Optional FK: `sale_order -> client.Order`
  - Optional shipping/billing FKs: `ship_to_address`, `billing_address`
  - Reverse children: `items` (`OrderItem`), `vendor_services` (`OrderVendorService`)
  - Status timestamps: `pending_at`, `placed_at`, `accepted_at`, `in_transit_at`, `out_for_delivery_at`, `delivered_at`, `returned_at`
- `OrderItem`
  - FK: `order`, `product -> inventory.Product`, `client_order_item -> client.OrderItem` (required), optional `client -> user.ClientUser`
  - Tracks `quantity` vs `received_quantity`
  - `amount` is DB-generated (`unit_cost * quantity`)
  - Can generate/save stock movement via product helper
- `OrderVendorService`
  - FK: `order`, `project`, optional `vendor_service`, optional `client_order_item`, optional `customer_order`
  - Stores rate, quantity, amount, and manual `ordering`
- `Vendor`
  - Contact/profile fields + vendor type + lead time
  - Integration hook fields storing dotted function paths
- `VendorService` and `VendorServicePricing`
  - Vendor-owned service catalog with optional quantity bands and price types (`per_unit`, `flat`, `percent`)
  - `PricingGroup` groups pricing rows for related rules

## Background jobs / async processing
- No Celery tasks or Django signal handlers are defined in this module.
- Invoice extraction/matching is synchronous request processing in views/services.

## External integrations and dependencies
- Internal app dependencies:
  - `inventory` (products, stock movement handling)
  - `client` (customer orders/items linkage)
  - `project` (task/project linkage for prepopulation)
  - `user` (addresses, staff, client users)
  - `library.Asset` via generic relation on `Order`
  - `ai_agents` (invoice extraction service + invoice schemas, badge models in tolerance helper)
- External/API dependencies:
  - `httpx` integration client for S&S Activewear (`purchase_order.integrations.ssactivewear`)
  - Pandas in S&S product parsing helper
  - DRF + django-filter + drf-spectacular
  - Pydantic schemas for invoice matching response composition

## Important settings, env vars, or operational assumptions
- S&S integration requires env vars:
  - `S_AND_S_ACCOUNT_ID`
  - `S_AND_S_API_KEY`
- `Vendor.path_place_order` must be a valid dotted import path (`module:function`) for automatic placement on status transition to `placed`.
- `prepopulate` depends on `project.Task` having `project`, `customer_order`, and optionally existing `purchase_order` linkage (inferred from query/select usage).
- `extract-*` invoice endpoints require PDF uploads; non-PDF files are rejected.

## Known caveats, edge cases, and design notes
- Status timestamp implementation is partly inferred from shared model cleaning:
  - `clean_status()` sets `<status>_at`, but it depends on model mixin/form cleaning flow; verify behavior in your save pipeline.
- Integration execution side effect:
  - Changing `Order.status` to `placed` can trigger external vendor order placement via dynamic import path.
- Nested update caveat (`OrderSerializer.update`):
  - `vendor_services` and `items` are popped with default `None` and then passed to upsert helpers that iterate input; partial updates omitting these arrays can fail unless calling layer always includes them.
- Code generation race risk:
  - `Order.generate_code()` uses `max(code)+1`; concurrent creates can race before uniqueness constraint enforcement.
- Invoice matching robustness:
  - Matching uses fuzzy/name/token logic with thresholds and size alias normalization; low-confidence matches are returned with warnings, not automatically rejected.
- Duplicate invoice flows:
  - There are two PDF endpoints: extract-only (`/extract-invoice/`) and extract+PO-match (`/orders/extract-and-match-invoice/`).
- Inferred stale helper:
  - `InvoiceMatchingService.check_invoice_amount_tolerance()` references `purchase_order.total_amount`, but `Order` model currently has no `total_amount` field/property in this module. Treat this method as potentially stale unless implemented elsewhere.
- S&S integration safety note:
  - `place_order()` currently sends `"testOrder": True`; production behavior depends on changing this flag.

## Daily maintenance note
- Review and refresh this README regularly.
- We run a nightly script to help keep package/app READMEs updated, but this file must still be validated against real code whenever major procurement logic, invoice matching, or integration behavior changes.




# Warehouse Workflow — Flowchart
End-to-end flow covering both product flows (warehouse ~85% and drop ship ~15%) with key automations and actors, based on the Scout Warehouse spec (WH-1 through WH-15).
```mermaid
flowchart TD
    Start([Jana creates PO]) --> Type{"fulfillment_type?"}
    Type -->|"drop_ship ~15%"| DS1["Vendor ships directly to client"]
    DS1 --> DS2{"Tracking status"}
    DS2 -->|"shipped / in_transit"| DS3["Billing badge to Jacqueline<br/>vendor cost x 1.40 markup"]
    DS2 -->|"returned / refused / lost"| DSF["Failure badge to Katie + Jana<br/>reship or cancel/refund"]
    DS3 --> DSEnd([Jacqueline invoices client])
    Type -->|"warehouse ~85%"| W1["Vendor ships to LFB warehouse<br/>WH-4 inbound pipeline visibility"]
    W1 --> W2{"Tracking = DELIVERED?"}
    W2 -->|"no, overdue 7+ days"| OD["Overdue badge to Jana"]
    W2 -->|"yes"| W3["PO enters Katie's receiving queue<br/>WH-5 / WH-6"]
    W3 --> RCV["Katie opens PO and verifies line items"]
    RCV --> WCheck{"Weight data on file?<br/>WH-1"}
    WCheck -->|"no, first-time product"| Manual["Manual count, then weigh one unit<br/>store unit_weight_grams"]
    WCheck -->|"yes"| Weigh["Weigh box: implied count = weight / unit weight"]
    Weigh --> Tol{"Discrepancy vs PO"}
    Tol -->|"<= 2% green"| OK["Auto-confirm count"]
    Tol -->|"2-10% yellow"| Verify["Verify / adjust count"]
    Tol -->|"> 10% red"| ManualCount["Manual count recommended"]
    Manual --> Qual["Quality check / putaway"]
    OK --> Qual
    Verify --> Qual
    ManualCount --> Qual
```