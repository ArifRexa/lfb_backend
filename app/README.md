# App Module (`app`)

## Module Purpose

The `app` module is the project-level infrastructure layer for the Django backend. It owns runtime configuration, API wiring, shared DRF behavior, Celery bootstrap/scheduling, Channels ASGI routing, and reusable utility primitives used by all feature apps.

It does **not** own domain business entities directly; instead it defines the cross-cutting framework that other modules (`billing`, `project`, `inventory`, etc.) run on.

## What This Module Owns

- Global Django configuration in `settings.py` (installed apps, middleware, auth, cache, storage, CORS, JWT, Celery beat schedule, Channels, logging).
- Root URL routing:
  - schema/docs + health endpoint in `urls.py`,
  - versioned API namespace mounts in `urls_api.py`.
- Runtime entrypoints and app bootstrap:
  - `asgi.py`, `wsgi.py`, `celery.py`, `__init__.py`.
- Cross-cutting middleware (`OverrideContentTypeMiddleware`).
- Shared utility framework in `app/utils/`:
  - base view classes/mixins,
  - serializer base classes,
  - filter/ordering backends,
  - pagination/parsers/renderers,
  - exception formatter/handler,
  - idempotency mixin,
  - model mixins and custom fields,
  - mail backend and generic helpers.

## Main Data Flow

- Request path:
  - Incoming request hits `app.urls` -> `/api/` routes are delegated to `app.urls_api` -> then delegated to specific app routers (`user`, `project`, `billing`, etc.).
- Shared DRF behavior from settings:
  - default auth is JWT (`rest_framework_simplejwt`),
  - default permission is authenticated access,
  - default response rendering uses `SuccessJsonResponse`,
  - default filtering combines DjangoFilter + custom search/audience/order backends,
  - custom standardized exception formatter/handler shapes error payloads.
- View framework flow:
  - Feature viewsets typically inherit `BaseModelViewSet` from `app.utils.views`,
  - action-specific serializer/queryset switching happens in that base class,
  - optional `extend_fields` query param expands serializer fields at runtime.
- Async flow:
  - Celery app bootstraps and autodiscovers tasks,
  - global beat schedule in `settings.py` triggers recurring tasks across modules (including `billing.recurring_quickbooks`).
- WebSocket flow:
  - `asgi.py` composes websocket routes from `notification` and `ai_agents`,
  - wraps them with JWT websocket middleware.

## API Endpoints And What Each Endpoint Does

Project-owned endpoints defined directly in `app`:

- `GET /health/`
  - Open endpoint (`AllowAny`) that checks DB connectivity (`SELECT 1`) and cache read/write.
  - Returns `200` when both checks pass, otherwise `503` with per-service status.
- `GET /api/schema/`
  - OpenAPI schema (versioned with `v1`).
- `GET /`
  - RapiDoc UI for schema.
- `GET /schema/elements/`
  - Stoplight Elements schema UI.
- `GET /schema/rapidoc/`
  - RapiDoc UI endpoint.
- `GET /schema/swagger-ui/`
  - Swagger UI endpoint.
- `GET /schema/redoc/`
  - ReDoc endpoint.

API aggregator mounts under `/api/v1/`:

- `user`, `library`, `learning`, `preference`, `project`, `notification`, `integration`, `client`, `purchase-order`, `inventory`, `ai-agents`, `billing`, `quoting`.

## Important Models And Relationships

This module does not define business-domain models. It provides abstract/shared model infrastructure:

- `ModelMixin`
  - Adds `created_by`, `updated_by` (via `django_userforeignkey`), timestamps, and `is_active`.
  - Calls `full_clean()` on every `save()`, and runs any `clean_<field>()` hooks.
- `NameModelMixin`
  - Extends `ModelMixin` with a required `name`.
- `CodeModelMixin`
  - Extends `ModelMixin` with numeric `code`, auto-generated on create, and computed `full_code`.
- `ModelManager`/`ModelQuerySet`
  - Standard active/inactive helpers (`all_active`, `all_inactive`).
- `CodeModelManager`
  - Bulk code assignment for code-based models.

Shared field primitives:

- `MoneyField`: decimal field defaulting to `max_digits=16`, `decimal_places=2`.
- `StatusField`: integer field bound to `ActivityStatusChoices`.

## Background Jobs / Async Processing

- Celery bootstrap in `app/celery.py`:
  - config from Django settings (`CELERY_*`),
  - autodiscovery + explicit import fallback for selected task modules.
- `app/tasks.py`:
  - `send_gmail_emails`: batch sends Gmail messages using custom Gmail backend.
- Global Celery Beat schedule in `settings.py` includes tasks across apps, including:
  - `billing.recurring_quickbooks`,
  - `integration.renew_gmail_watches`,
  - `project.tasks.stop_all_running_timers`,
  - `inventory.tasks.check_stock_levels_task`,
  - `quoting.tasks.expire_old_quotes`,
  - several `ai_agents` periodic tasks.
- ASGI websocket stack handles async channels traffic for notification and AI agent sockets.

## External Integrations And Dependencies

- DRF ecosystem: `rest_framework`, `django_filters`, `drf_spectacular`, `drf_standardized_errors`.
- Async/queue stack: `celery`, `django_celery_beat`, `django_celery_results`, `channels`, `channels_redis`, `daphne`.
- Storage and cache: S3-compatible backend via `django-storages`, Redis cache backend.
- Auth/security related: JWT (`simplejwt`), OAuth provider, custom auth backend.
- Email backend integration:
  - Gmail API via service account (`googleapiclient`, `google.oauth2.service_account`) in `GmailBackend`.
- Logging integration includes optional Loki handler (`logging_loki`) and optional file logging for AI agents.

## Important Settings, Env Vars, Or Operational Assumptions

Critical assumptions from `settings.py`:

- Environment loading:
  - `.env` and `.secrets/aws.secret` are read at startup.
- Database defaults to PostgreSQL; local fallback values are present for host/user/password.
- Default auth/permission:
  - JWT auth is expected globally; unauthenticated access must be explicitly overridden.
- Redis is required for:
  - Django cache backend,
  - Channels layer host,
  - Celery broker (default `redis://localhost:6379/0`).
- Storage expects S3-compatible env vars (`AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_STORAGE_BUCKET_NAME`, `AWS_S3_ENDPOINT_URL`, etc.).
- Integration-specific env vars are centralized here (Slack, Gmail, Fireflies, OpenAI/Anthropic, frontend URL).

## Known Caveats, Edge Cases, And Design Notes

- `SECRET_KEY` is hardcoded in `settings.py` (inferred operational risk unless overridden in deployment process).
- Production CORS currently allows all origins (`CORS_ALLOW_ALL_ORIGINS=True`) even when `DEBUG=False` (inferred security risk).
- `OverrideContentTypeMiddleware` forces missing `Content-Type` requests to `application/json`, which can mask malformed clients.
- `BaseModelSerializer` excludes `created_by`, `updated_by`, `deleted_at`, `is_active` by default unless explicitly ignored in serializer meta.
- `ModelMixin.save()` always runs `full_clean()`, so write paths can fail on validation that some callers may not expect.
- `IdempotencyMixin` requires idempotency key for enabled unsafe actions and caches both success/error responses for 24h; request-body hash mismatch with same key raises validation error.
- `GmailBackend.send_messages()` dispatches asynchronously only if Celery workers respond to ping; otherwise it falls back to direct call.
- `CustomAutoSchema` imports `ImproperlyConfigured` from `allauth.utils`, but allauth apps are disabled in settings (inferred potential import fragility if dependency is missing).
- `CleanersNotAllowed` checks `request.user.user_role`, while most code uses `role`; this may be inconsistent depending on actual user model fields (inferred from code).

## Daily Maintenance Note

This README should be reviewed and refreshed regularly. A nightly script runs to keep package/app README files updated, but this document must still be validated against the real code whenever major logic, routing, shared utilities, or configuration behavior changes.
