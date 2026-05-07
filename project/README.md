# Project Module (`project`)

## Module purpose
This module is the project execution backbone: it manages projects, task workflows, status/timeline tracking, time tracking, catalog metadata for project intake, and project-facing APIs used by operations and clients.

## What this module owns
- Core project lifecycle:
  - `Project`, `ProjectProposal`, `ProjectStatusTracking`, `ProjectAsset`, `ProjectMerchItem`, `ProjectAdditionalFee`.
- Task lifecycle and production workflow:
  - `Task` (including subtasks/revisions via proxies), `TaskStatusTracking`, `TaskComment`, `TaskAsset`, `TaskTaggedObject`, `TimeTracker`, `Section`.
- Catalog/reference data:
  - `WorkType`, `MerchItem`, `DecorationMethod`, `DeliveryMethod`, `MerchItemBrandSuggestion`.
- Extended intake/versioning models:
  - `Opportunity`, `ProposalVersion`, `HandoffChecklist`.
- API endpoints for projects/tasks/catalog/sections/time trackers and pipeline summaries.
- Signals for status tracking + notifications + async triggers.
- Utility/command support for Asana Excel imports and PostgreSQL search bootstrap.

## Main data flow
- Project creation/update:
  - `ProjectSerializer` supports nested `merch_items` sync (upsert/delete semantics by id).
  - Project status updates are routed through `ProjectStatusUpdateSerializer` via `projects/{id}/update-status`.
  - Status changes create timeline rows (`ProjectStatusTracking`) and set `<status>_at` timestamps via signals.
- Task creation/update:
  - `TaskSerializer` handles rich task payloads and tagged objects.
  - Status changes use dedicated endpoints (`tasks/{id}/update-status` or `tasks/{id}/status`) and permission checks.
  - Task lifecycle changes create `TaskStatusTracking` records through signals.
- Subtasks and revisions:
  - `SubTask` and `TaskRevision` are proxy models over `Task`.
  - Revision creation enforces project revision limits and can drive parent task status synchronization.
- Time tracking:
  - Task-level timer fields (`timer_started_at`, `timer_elapsed`, `is_timer_running`) plus per-user/day `TimeTracker`.
  - API endpoints start/stop/report timers; nightly task can force-stop running timers.
- Notifications and automation:
  - Signals emit notifications for project/task changes and comment mentions.
  - Approving a project (`pending -> owner_approved`) queues AI product-order generation task.

## API endpoints and what each endpoint does
Router endpoints (from `project/urls.py`):
- `/projects/`, `/archived-projects/`
- `/tasks/`, `/archived-tasks/`
- `/production-task-pipeline/`
- `/sections/`
- `/time-tracker/`
- `/project-proposals/`
- `/merchandise-orders/`
- `/additional-fees/`
- `/catalog/work-types/`, `/catalog/merch-items/`, `/catalog/decoration-methods/`, `/catalog/delivery-methods/`

Key project actions (`ProjectViewSet`):
- `GET /projects/export/xlsx`
- `GET /projects/calendar` (optional timeline embedding)
- `GET /projects/list-mini`
- `PATCH /projects/{id}/update-status`
- `GET|POST /projects/{id}/files`
- `GET /projects/{id}/assets`
- `GET /projects/time-tracking` and `GET /projects/{id}/time-tracking`
- `GET /projects/{id}/generate-tasks` (AI task generation via `ai_agents.agents.generate_tasks_for_project`)
- `POST /projects/upload-asana-project` (marked unsafe in code comment; no permission class on action)

Archived project actions:
- `PATCH /archived-projects/{id}/unarchive`

Task actions (`TaskViewSet`):
- Reporting/export:
  - `GET /tasks/reports/billable-tasks`
  - `GET /tasks/reports/billable-tasks/export/xlsx`
  - `GET /tasks/export/xlsx`
  - `GET /tasks/summary`
- Assignment/status/timer:
  - `POST /tasks/{id}/assign-user`
  - `PATCH /tasks/{id}/update-status`
  - `GET|POST|PATCH /tasks/{id}/status`
  - `POST /tasks/{id}/start-timer`
  - `POST /tasks/{id}/stop-timer`
  - `GET /tasks/{id}/timer-status`
  - `PATCH /tasks/{id}/update-user-tracker-timer`
  - `GET /tasks/{id}/status-tracking`
- Task structure:
  - `GET /tasks/{id}/subtasks`
  - `GET|POST /tasks/{id}/revisions`
  - `GET /tasks/{id}/generate-revision-description` (AI)
- Files/comments:
  - `GET|POST /tasks/{id}/files`
  - `DELETE /tasks/{id}/delete-asset/{task_asset_id}`
  - `GET|POST /tasks/{id}/comments`
  - `GET|PUT|PATCH|DELETE /tasks/{id}/comments/{comment_pk}`
- AI suggestion workflow:
  - `POST /tasks/{id}/accept-ai-suggestion`
  - `POST /tasks/{id}/reject-ai-suggestion`
- List helpers:
  - `GET /tasks/running-task-list`
  - `GET /tasks/active-timetracker-users`
  - `GET /tasks/{id}/user-wise-timer-elapsed-total-breakdown`
  - `GET /tasks/list-mini`

Archived task action:
- `PATCH /archived-tasks/{id}/unarchive`

Production pipeline endpoints:
- `GET /production-task-pipeline/clientwise-tasks`
- `GET /production-task-pipeline/projectwise-tasks`

Catalog actions:
- `GET /catalog/work-types/catalog`
- `GET /catalog/merch-items/selector`

Additional fee action:
- `POST /additional-fees/extract-general-invoice` (general invoice extraction for bill prep; accepts PDF/images)

## Important models and relationships
- `Project`
  - Client-owned request/work container with status lifecycle timestamps.
  - Related: `tasks`, `sections`, `proposal` (one-to-one), `merch_items`, `additional_fees`, `assets` (generic relation), `handoffs`.
- `Task`
  - Belongs to `Project`; may reference `parent`, `depends_on`, and `parent_version`.
  - Can link downstream business objects: `purchase_order`, `customer_order`, `billing`, `shipment`.
  - Includes AI suggestion fields and separate `production_stage` pipeline fields.
- Proxy task models:
  - `SubTask` (`parent`-based), `TaskRevision` (`parent_version`-based), `TaskArchive` (archived tasks).
- Tracking models:
  - `ProjectStatusTracking`, `TaskStatusTracking` are append-only audit/timeline logs from signals.
  - `TimeTracker` tracks per-user task timing sessions by date.
- Catalog models:
  - `WorkType` -> many `MerchItem`
  - `MerchItem` -> many `DecorationMethod`, many `MerchItemBrandSuggestion`
  - `WorkType` <-> `DeliveryMethod` M2M
- Proposal/intake extensions:
  - `Opportunity` (pre-proposal intake)
  - `ProposalVersion` (immutable version snapshots)
  - `HandoffChecklist` (stage readiness checks)

## Background jobs / async processing
- Celery task in this module:
  - `project.tasks.stop_all_running_timers`: bulk-stops active task timers and active `TimeTracker` sessions.
- Signal-triggered async job:
  - On project status transition `pending -> owner_approved`, signal attempts to enqueue `ai_agents.tasks.generate_product_order_from_project_task`.
- AI endpoints (`generate-tasks`, `generate-revision-description`, invoice extraction) are request-driven and depend on external AI services.

## External integrations and dependencies
- Internal app dependencies:
  - `user`, `client`, `purchase_order`, `billing`, `library`, `notification`, `ai_agents`.
- Search/DB dependencies:
  - PostgreSQL-specific full-text + trigram search (`SearchVector`, trigram similarity, GIN indexes).
  - `ensure_pg_trgm` command bootstraps required extension/indexes.
- File/data tooling:
  - Pandas for Excel import pipeline.
  - BeautifulSoup for stripping/sanitizing task descriptions and mention parsing.

## Important settings, env vars, or operational assumptions
- PostgreSQL is effectively required for configured task search/index strategy.
- `ProjectConfig.ready()` imports signals; status tracking/notifications depend on app startup with signals loaded.
- Excel import expects Asana export-like `.xlsx` structure and column names used in `project/utils/excel_import.py`.
- AI-backed endpoints assume AI provider configuration exists in dependent `ai_agents` services.

## Known caveats, edge cases, and design notes
- Status permission scope bug risk (inferred from code):
  - `has_task_status_change_permission` determines task scope via `if/elif` order that makes the `"revision"` branch unreachable.
- Status API inconsistency:
  - `TaskSerializer.validate_status` rejects status updates on existing tasks, but dedicated status serializers/actions allow updates; clients should use action endpoints for status changes.
- `get_or_set_status` response path appears inconsistent:
  - For `GET`, it builds a dict via `.values(...)` then serializes with `TaskUpdateStatusSerializer`, which is model-oriented (inferred fragile behavior).
- Unwired import views:
  - `ExcelImportView` and `BulkExcelImportView` exist but are not registered in `project/urls.py`.
- Potential stale references:
  - `project/serializers/__init__.py` exports symbols not defined in current serializer modules.
  - `MerchandiseOrderAdmin` references fields that are not present on the current `Project`/proxy model (inferred admin drift).
- Unsafe endpoint note in source:
  - `upload-asana-project` action is marked TODO/unsafe and explicitly has empty `permission_classes`.
- Timer correction endpoint behavior:
  - `update-user-tracker-timer` deletes all user trackers for a task before recreating one and adjusting `task.timer_elapsed`; use carefully.

## Daily maintenance note
- Review and refresh this README regularly.
- We run a nightly script to help keep package/app READMEs updated, but this file must still be validated against real code whenever major project/task workflow logic changes.
