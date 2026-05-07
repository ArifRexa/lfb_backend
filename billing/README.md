# Billing Module (`billing`)

## Module Purpose

The `billing` module manages receivables (`Invoice` via `Bill`), payables (`PayableBill`), invoice composition (multiple line families), and QuickBooks Online (QBO) synchronization flows for approval, sending, payment reconciliation, and payable bill creation.

It also exposes reporting/billing-assist endpoints for billable projects/tasks and invoice audit breakdowns used by frontend billing workflows.

## What This Module Owns

- Core billing domain models: `Bill` (invoice/receivable), `PayableBill`, `InvoicePayment`, `InvoiceAsset`, `QBOWebhookLog`.
- Invoice line-item models:
  - `InvoiceProductLineItem` (parent + sub-line model pattern),
  - `InvoiceVendorServiceLine`,
  - `InvoiceAdditionalFeeLine`,
  - `ProjectTimeTrackerLine`,
  - `InvoiceTaskLine`,
  - `InvoicePOLine` (+ through links for PO items/services),
  - `InvoiceCOLine` (+ through links for CO items/services),
  - `InvoiceShipmentLine`.
- REST API viewsets for invoices, payable bills, invoice assets, billable projects, and QuickBooks auth/webhook endpoints.
- QBO integration layer in `integrations/quickbooks.py` (OAuth token lifecycle, invoice/bill creation, attachments, webhook payment sync).
- Async tasks in `tasks.py` for recurring payable bill push and HTML email sending.
- AI-driven aggregation services in `services/invoice_aggregation.py` and `services/billing_email_processor.py` (partially active/in-use, see caveats).

## Main Data Flow

- Invoice create/update (`InvoiceViewSet`) uses `InvoiceSerializer` with nested upsert methods.
- Nested line payloads are merged via bulk operations:
  - existing rows updated when `id` matches,
  - missing rows deleted,
  - arrays set to `[]` clear that line family,
  - omitted arrays leave existing rows unchanged.
- `Bill` monetary fields use DB-generated columns:
  - `tax_total` from `tax_type/tax_value/taxable_amount`,
  - `discount_total` from `discount_type/discount_value`,
  - `total_amount = subtotal + tax_total - discount_total`.
- Approval/send flow:
  - `POST /invoices/{id}/approve/` creates QBO invoice and uploads non-email attachments.
  - `POST /invoices/{id}/send-to-client/` sends QBO invoice email and uploads email-only attachments.
- QBO webhook flow (`quickbooks-integration/listen-webhook`) ingests payment events and upserts `InvoicePayment` rows by QBO IDs.
- Payables flow:
  - `POST /bills/{id}/approve/` creates QBO bill from `PayableBill.line_items` and marks bill approved.

## API Endpoints And Behavior

Base routes from `billing/urls.py`:

- `GET /billing/billable-projects/`
  - Read-only list of projects with computed billing type/amount and optional status filtering (`almost_ready_to_bill`, `billable`, `billed`, `paid`, `cancelled`).
- `GET|POST|PUT|PATCH|DELETE /billing/bills/` (`PayableBillViewSet`)
  - CRUD for payable bills.
  - `POST /billing/bills/{id}/approve/`: creates QBO bill (requires `expense_account_id` query param), stores `qbo_id`, moves to approved.
  - `GET /billing/bills/get_expense_accounts/`: fetches/caches QBO expense accounts (24h cache key `billing:qbo:expense_accounts`).
- `GET|POST|PUT|PATCH|DELETE /billing/invoices/` (`InvoiceViewSet`)
  - CRUD for receivable invoices with nested line families.
  - `GET /billing/invoices/billable-order-items/?project=<id>`: order items grouped by parent product/variant for invoice construction.
  - `GET /billing/invoices/billable-tasks/?project=<id>`: billable task candidates with computed pricing components.
  - `GET /billing/invoices/receivables/?status=<ready_to_bill|generated|sent|paid|overdue>`: mixed project+invoice receivables feed.
  - `POST /billing/invoices/{id}/approve/`: QBO invoice creation + attachment upload; status draft->approved.
  - `POST /billing/invoices/{id}/send-to-client/`: QBO send operation; status approved->sent.
  - `GET|POST /billing/invoices/{id}/payments/`: list/create local invoice payments.
  - `PATCH /billing/invoices/{id}/update-status/`: direct status patch.
  - `GET /billing/invoices/co-audit/{customer_order}/`: CO-to-PO/service cost audit payload.
- `GET|POST|PUT|PATCH|DELETE /billing/invoice-assets/`
  - CRUD for `InvoiceAsset` links (`asset` + `is_email_attachment`).
- `GET|POST /billing/quickbooks-integration/authorize-code/`
  - Exchanges OAuth code, persists token cache, redirects to provided `next/state/referer` when available.
- `GET|POST /billing/quickbooks-integration/listen-webhook/`
  - Receives CloudEvents/JSON webhook payload and executes payment sync handler.

## Important Models And Relationships

- `Bill`
  - FK: `client`, optional `order`, optional `project`, optional `billing_email`.
  - GFK-style attachment pattern via `assets = GenericRelation("library.Asset")`.
  - Status lifecycle with timestamp fields (`draft_at`, `approved_at`, `sent_at`, `paid_at`, `deposited_at`, `cancelled_at`).
  - `code` is property-based (`INV-<pk padded>`), not stored column.
- `Invoice`
  - Proxy model over `Bill`; all invoice APIs operate on this proxy.
- `PayableBill`
  - Generic payee target via `content_type/object_id/payee`.
  - Stores payable `line_items` JSON and generated `total_amount`.
  - Supports recurrence (`is_recurring`, `run_day`, `start_date`, `end_date`, `parent`).
- Invoice line families
  - Product lines support parent/sub-line structure in a single model (`parent` FK to self).
  - PO/CO lines support grouped many-to-many inclusion of source items/services through explicit junction models.
  - `InvoiceTaskLine.task` is `OneToOneField` to `project.Task`, enforcing one invoice-task-line per task.
- `InvoicePayment`
  - Local ledger of payment amounts tied to invoice, optionally linked by `qbo_id`.
- `InvoiceAsset`
  - Connects invoice to `library.Asset`; flag controls whether attachment should be included in send-to-client operation.

## Background Jobs / Async Processing

- Celery tasks:
  - `billing.recurring_quickbooks`
    - Picks recurring payable bills matching today’s `run_day`, creates QBO bills, creates child cloned payable records, and disables recurrence on parent.
  - `billing.send_bill_email`
    - Renders styled HTML+text email and optionally fetches PDF via URL for attachment before sending via `EmailMultiAlternatives`.
- Webhook-driven async-style processing:
  - QBO webhook endpoint writes `QBOWebhookLog` and triggers payment synchronization logic.

## External Integrations And Dependencies

- QuickBooks Online SDK + Intuit OAuth (`quickbooks`, `intuitlib`).
- DRF + drf-spectacular for API endpoints and schema annotations.
- PostgreSQL-specific query features (`ArrayAgg`, `GeneratedField`, advanced annotations/subqueries).
- Cross-app dependencies:
  - `project` (billable projects/tasks/time),
  - `client` (orders/order items/shipments),
  - `purchase_order` (vendors, PO items/services),
  - `library` (assets/attachments),
  - `integration` (billing email linkage).
- AI extraction services:
  - `ai_agents.services.invoice_extractor` in aggregation service,
  - `ai_agents.services.general_invoice_extractor` imported in views (currently not wired in observed endpoints).

## Important Settings, Env Vars, And Operational Assumptions

- QBO auth/client settings expected:
  - `QBO_APP_CLIENT_ID`
  - `QBO_APP_SECRET`
  - `QBO_APP_ENVIRONMENT`
  - `QBO_APP_AUTH_REDIRECT_URI`
  - `QBO_APP_COMPANY_ID`
  - Optional bootstrap tokens: `QBO_APP_ACCESS_TOKEN`, `QBO_APP_REFRESH_TOKEN`
- `FRONTEND_URL` is used for OAuth return-state fallback and redirect normalization.
- Django cache backend is required for QBO token/account caching behavior.
- Invoice math assumes DB support for generated fields; API writes should treat `tax_total`, `discount_total`, `total_amount` as computed/read-only outputs.

## Known Caveats, Edge Cases, And Design Notes

- Inferred from code: `PayableBillViewSet.approve` compares/status-sets with `BillStatusChoices` values instead of `PayableBillStatusChoices`; values overlap for approved but conceptually mixed enums.
- Inferred from code: `PayableBillViewSet.get_expense_accounts` calls `Account.query(...)` but no `Account` import is present in `views.py`; this likely raises `NameError` at runtime.
- Inferred from code: `billing/services/billing_email_processor.py` appears out of sync with current `Bill` schema (references fields/relations like `line_items`, `tax_rate`, `tax_amount`, `purchase_orders`, `attach_vendor_invoice` not present on current `Bill` model).
- Inferred from code: `build_qbo_po_lines` calls `get_item_ref` with an already-resolved dict in one path (`get_item_ref(qb_client, get_item_ref(...))`), which looks incorrect and may produce invalid `ItemRef`.
- `InvoiceSerializer.to_representation` mutates each line dict (`pop("purchase_order")`) while regrouping; currently safe for response generation but is a mutation-heavy pattern.
- `InvoiceTaskLine.save()` assumes `task` exists when auto-filling `name`; missing `task` can raise when `name` empty.
- Tests in `billing/tests.py` still post legacy fields such as `line_items`, `tax_total`, `total_amount` and do not cover current nested line + QBO paths end-to-end.

## Daily Maintenance Note

This README should be reviewed and refreshed regularly. A nightly script updates package/app README files, but this document must still be validated against real code whenever billing logic, serializer contracts, QBO integration behavior, or model fields change.
