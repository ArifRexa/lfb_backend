# Notification Module (`notification`)

## Module purpose
This module provides in-app notifications with per-recipient read tracking, REST APIs for listing and read-state updates, and real-time delivery over WebSockets.

## What this module owns
- Notification domain models:
  - `Notification` (content, type, optional generic target object)
  - `NotificationRecipient` (per-user delivery/read record)
- Notification typing/templates:
  - `NotificationTypeChoices` and template rendering helper.
- API layer:
  - `NotificationViewSet` for user-scoped listing, filtering, read actions, and count summary.
- Real-time delivery:
  - Post-save signal on `NotificationRecipient` enqueues Celery delivery after commit.
  - `deliver_realtime_notifications` Celery task publishes to Channels groups.
  - `NotificationConsumer` WebSocket endpoint and routing.
  - JWT WebSocket auth middleware.
- Helper utility:
  - `send_notification(...)` convenience function for role/user fan-out.
  - `enqueue_realtime_delivery(...)` schedules WS fan-out via `transaction.on_commit`.

## Main data flow
- Creating notifications:
  - `Notification.add_notification(...)` creates one `Notification`, then sets recipients via M2M.
  - `Notification.add_notification_for_type(...)` renders title/message templates and bulk-creates `NotificationRecipient` rows directly.
- Real-time fan-out:
  - `post_save` on `NotificationRecipient` (or bulk helpers) calls `enqueue_realtime_delivery`.
  - After DB commit, Celery task `deliver_realtime_notifications` runs.
  - Task sends payload to Channels group `user_<user_id>`.
  - Connected WebSocket clients in that group receive JSON event.
- Reading notifications:
  - Per-notification read: `mark_as_read` action updates unread recipient row for current user.
  - Bulk read: `mark_all_as_read` updates all recipient rows for current user.
- Listing/filtering:
  - Queryset is scoped to notifications where current user is a recipient.
  - Annotates `is_read` based on recipient row for that user.
  - FilterSet supports `read_status` (`read`, `unread`, `all`) and `notification_type`.

## API endpoints and what each endpoint does
Router base:
- `/notifications/` (`NotificationViewSet`)

Core endpoints:
- `GET /notifications/`
  - Returns current user’s notifications, newest first, paginated (`StandardLimitOffsetPagination`).
  - Supports filters:
    - `read_status=read|unread|all`
    - `notification_type=<choice>`
- `POST /notifications/{id}/mark-as-read`
  - Marks the current user’s recipient row for that notification as read.
- `POST /notifications/mark-all-as-read`
  - Marks all current user notifications as read.
- `GET /notifications/count-summary`
  - Returns aggregate counts for current user:
    - `all`, `unread`, `read`.

WebSocket endpoint:
- `ws/notifications/` (Channels consumer)
  - Requires JWT token in query string key `jwt`.
  - Authenticated connections join user-specific group `user_<id>`.
  - Receives pushed notification JSON payloads from Celery-delivered channel events.

## Important models and relationships
- `Notification`
  - Fields: `title`, `message`, `created_at`, `notification_type`.
  - Optional generic target via `content_type` + `object_id` (`GenericForeignKey`).
  - Recipients via M2M to `user.User` through `NotificationRecipient`.
- `NotificationRecipient`
  - FK: `notification`, `user`.
  - Fields: `delivered_at`, `read_at`.
  - Unique constraint per `(notification, user)`.
  - Ordering by newest `delivered_at`.
- Relationship behavior:
  - Read-state is recipient-specific; one notification can be read by one user and unread by another.

## Background jobs / async processing
- Celery task `notification.deliver_realtime_notifications(recipient_ids)`:
  - Loads `NotificationRecipient` rows and publishes to Channels group `user_<id>`.
  - Retries up to 3 times with backoff on failure.
- Enqueue path:
  - `enqueue_realtime_delivery(recipient_ids)` wraps `transaction.on_commit` + `.delay(...)`.
  - Used by `post_save(NotificationRecipient)` and bulk-create helpers so pushes never run inside an open transaction or on the request thread.
- Requires a running Celery worker (same Redis broker as the rest of the app).

## External integrations and dependencies
- Django/DRF:
  - Django ORM, GenericForeignKey, DRF ViewSet/serializers/filtering.
- Celery:
  - Shared task for async WebSocket fan-out (Redis broker).
- Channels stack:
  - `channels`, channel layers, async consumer.
- JWT auth for websockets:
  - `rest_framework_simplejwt` validation in middleware.
- Cross-app dependencies:
  - `user.User` recipients.
  - Generic content objects from other apps (project/task/etc.) via contenttypes.

## Important settings, env vars, or operational assumptions
- Realtime delivery assumes Channels and channel layer are configured at project level.
- Celery worker must be running; otherwise DB rows are created but WS push is deferred until a worker processes the queue.
- WebSocket auth assumes SimpleJWT setup and valid token passed as query param `jwt`.
- API auth/permissions are inherited from global/base viewset behavior (no app-local permission class overrides in this module).

## Known caveats, edge cases, and design notes
- Template helper edge case:
  - `NotificationTypeChoices.get_template_text(...)` returns empty string for unknown type; `add_notification_for_type(...)` expects `(title, message)` unpacking, so unknown/missing mappings can fail.
- Blank message behavior:
  - `add_notification_for_type(...)` only creates notification if rendered `message` template object is truthy; types with no message template may not create anything.
- Delivery failure visibility:
  - Channel-layer errors are logged in the Celery task and retried; silent `pass` is no longer used on the request path.
- Middleware behavior:
  - WebSocket middleware raises `ValueError` when `jwt` query param is missing, which may close handshake as server error depending on ASGI handling.
- Duplicate event prevention:
  - `add_notification_for_type(...)` and `send_notification(...)` enqueue delivery after bulk insert because `bulk_create` does not emit `post_save`.

## Daily maintenance note
- Review and refresh this README regularly.
- We run a nightly script to help keep package/app READMEs updated, but this file must still be validated against real code whenever notification delivery, filtering, or realtime auth logic changes.
