# Client Module (`client`)

## Module purpose

`client` manages client-facing commercial execution after project intake: client profile data, brand kits, customer orders, order line items, shipments, and shipment tracking updates from ShipStation.

It also provides reporting endpoints for client summaries and project time-tracking exports.

## What this module owns

- Client profile domain (`ClientProfile`) and client brand system (`BrandKit`).
- Customer order lifecycle (`Order`, `OrderItem`) including status timestamps and task hooks.
- Shipment lifecycle (`Shipment`, `ShipmentItem`) including ShipStation placement and webhook status updates.
- Client API endpoints for:
  - brand kit CRUD
  - order CRUD + export
  - read-only order item listing
  - action-required task list for clients
  - shipment CRUD + webhook endpoints
  - client summary + project time-tracking reports
- Shipping-related integrations and estimation helpers:
  - `client.integrations.shipstation`
  - `client.services.shipping_estimator`

## Main data flow

- Orders are created with nested items through `OrderSerializer.create()`.
- On `Order` creation, a `post_save` signal creates a project task (`New Merchandise Order Received`) and tags it back to the order via `TaskTaggedObject`.
- Order status transitions set status timestamps through `clean_status`; delivering an order triggers `on_set_status_delivered()` to create a "Generate Invoice" project task.
- Shipments are created/updated with nested shipment items through `ShipmentSerializer`; item upsert is allowed while shipment is pending.
- Changing a shipment to `placed` triggers `Shipment.on_status_placed()`:
  - marks as ShipStation-managed
  - formats payload
  - sends shipment creation request to ShipStation
  - stores ShipStation shipment ID if returned
- ShipStation tracking webhooks update local shipment status/tracking fields and send internal notifications to production/project leads.

## API endpoints and what each endpoint does

Routes are registered under this app router plus one explicit webhook path.

- `brand-kits/` (`BrandKitViewSet`)
  - standard CRUD for client brand kits.
- `orders/` (`OrderViewSet`)
  - standard CRUD for customer orders with nested line items.
  - `GET /orders/export/xlsx`: exports filtered orders with item counts.
- `order-items/` (`OrderItemViewSet`)
  - read-only list/retrieve/head/options for order line items.
- `action-required-tasks/` (`ActionRequiredTaskViewSet`)
  - read-only list of review-state tasks relevant to client projects.
- `shipments/` (`ShipmentViewSet`)
  - standard CRUD for shipments and nested shipment items.
  - `GET|POST /shipments/shipstation-tracking-webhook`: lightweight webhook action that updates shipments from `TRACK_EVENT_V2` payload format.
- `clients/` (`ClientViewSet`)
  - standard client-user list/retrieve from `User(role=CLIENT)`.
  - `GET /clients/{id}/summary`: aggregated project/order/task status counts for one client.
  - `GET /clients/reports/projects-time-tracking`: per-project tracked hours summary.
  - `GET /clients/reports/projects-time-tracking/export/xlsx`: xlsx export of tracked hours report.
- Explicit webhook endpoint
  - `POST /webhooks/shipstation/tracking/` (`ShipStationTrackingWebhookView`)
  - accepts ShipStation resource webhook, fetches shipment resource from ShipStation API, maps status, updates matching local shipment, and notifies internal staff.

## Important models and relationships

- `ClientProfile`
  - one-to-one with `user.ClientUser` (`role=CLIENT`).
  - stores company/contact metadata.
- `BrandKit`
  - FK to top-level client user (`user.User` with role constraints).
  - stores tone/design style plus structured color/typography JSON.
- `Order`
  - FK to client and project, optional FK to task.
  - optional source references from integration objects (`GmailEmail`, `FirefliesMeeting`, `SlackMessage`) for AI-generated order provenance.
  - many-to-many `staffs`.
  - generated code field (`CO-XXX`) persisted in DB.
  - generic relation to `TaskTaggedObject`.
- `OrderItem`
  - FK to order and inventory product.
  - tracks ordered vs delivered quantities, cost/price, per-item status timestamps.
- `Shipment`
  - optional FK to order + derived client relationship.
  - address links (`ship_from`, `ship_to`, `return_to`).
  - status timestamps and ShipStation metadata (`is_shipstation_order`, `shipstation_shipment_id`).
  - generated amount from `subtotal + tax_amount`.
- `ShipmentItem`
  - FK to shipment and product.
  - optional FK to originating `OrderItem`.
  - generated amount from `unit_price * quantity`.

## Background jobs / async processing

- No `client/tasks.py` Celery tasks are defined in-module.
- Async-like behavior is event-driven inside model/view hooks:
  - `Order` `post_save` signal creates project tasks.
  - shipment status transition hook calls ShipStation API synchronously during save.
  - ShipStation webhook view performs synchronous API fetch/update/notification flow.

## External integrations and dependencies

- ShipStation API:
  - outbound shipment creation from `Shipment.on_status_placed()`
  - webhook ingestion + follow-up resource fetch in `ShipStationTrackingWebhookView`.
- `inventory` app (`Product`) for order and shipment line items.
- `project` app (`Project`, `Task`, `TaskTaggedObject`, `TimeTracker`) for linkage and reporting.
- `integration` app source tracing (`GmailEmail`, `FirefliesMeeting`, `SlackMessage`) on orders.
- `notification` app for shipment status-change notifications.
- DRF + custom base mixins/views/serializers from `app.utils`.

## Important settings, env vars, or operational assumptions

- ShipStation integration requires environment variables:
  - `SHIPSTATION_V2_API_KEY`
  - `SHIPSTATION_API_URL`
  - `SHIPSTATION_STORE_ID`
  - optional `SHIPSTATION_CARRIER_ID` in Django settings.
- Shipment placement assumes ShipStation credentials and address/item data are valid when status moves to `placed`.
- Client reporting endpoints assume project/task time tracking is populated in `project.TimeTracker`.
- `Order.activate()` depends on `ai_agents.services.badge_rules.BadgeRulesEngine` availability to enforce blocking badge rules.

## Known caveats, edge cases, and design notes

- Inferred from code: `ClientDetailsSerializer` exists but is not wired to an active endpoint in current `ClientViewSet`; the client detail payload may be partially superseded by `summary`.
- Inferred from code: `ShipmentViewSet.shipstation_tracking_webhook` sets `Shipment.status` from raw webhook `status_description` without mapping to `ShipmentStatusChoices`, which can diverge from enum values.
- Inferred from code: there are two ShipStation webhook handlers (`ShipmentViewSet` action and standalone `ShipStationTrackingWebhookView`) with overlapping responsibilities.
- Inferred from code: standalone ShipStation webhook mentions signature verification, but no HMAC verification is currently implemented/enforced.
- Inferred from code: shipment status-change notification reuses `NotificationTypeChoices.LOW_STOCK_ALERT` instead of a shipment-specific type.
- `Shipment.on_status_placed()` performs external API calls during model save path; failures are logged but do not automatically roll back shipment status change.
- `client/tests.py` is placeholder-only; module test coverage is effectively absent.

## Daily maintenance note

This README should be reviewed and refreshed regularly.  
A script runs every night to help keep package/app README files updated, but this document should still be validated against the real code whenever major logic changes happen.
