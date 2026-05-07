# Preference Module (`preference`)

## Module purpose
This module stores per-user UI/state preferences and exposes CRUD-style API access, including a dedicated `me` endpoint for authenticated users to read/update their own preference record.

## What this module owns
- `UserPreference` model (one row per user) with JSON preference buckets:
  - `menu_preferences`
  - `task_filters`
  - `project_filters`
- Serializer:
  - `UserPreferenceConfigSerializer` (`fields="__all__"`).
- API endpoint wiring:
  - `UserPreferenceViewSet` under `/user-preferences/`.
  - Custom `/user-preferences/me/` self-service action.
- Data migration splitting legacy nested filters from `menu_preferences` into dedicated columns.

## Main data flow
- Accessing `GET /user-preferences/me/`:
  - Uses `get_or_create(user=request.user)` to ensure the caller always has a preference row.
  - Returns serialized preference payload.
- Updating `PATCH/PUT /user-preferences/me/`:
  - Reuses the same `get_or_create` result.
  - Validates and saves request data via serializer.
  - Enforces `user=request.user` on save.
- Generic viewset endpoints also exist through `BaseModelViewSet` for full `UserPreference` queryset access.

## API endpoints and what each endpoint does
Registered router base:
- `/user-preferences/` (`UserPreferenceViewSet`)

Inherited standard viewset routes (from `BaseModelViewSet` / DRF ModelViewSet):
- List/retrieve/create/update/delete routes for `UserPreference` objects (exact availability depends on base viewset and global permissions).

Custom action:
- `GET /user-preferences/me/`
  - Returns current authenticated user's preference row, creating it if missing.
- `PATCH /user-preferences/me/`
  - Partially updates current authenticated user's preferences.
- `PUT /user-preferences/me/`
  - Fully updates current authenticated user's preferences.

## Important models and relationships
- `UserPreference`
  - `user`: `OneToOneField` to `user.User` with `related_name="preference"`.
  - JSON fields for menu/layout and filter state:
    - `menu_preferences` (default `{}`)
    - `task_filters` (default `{}`)
    - `project_filters` (default `{}`)
- Relationship behavior:
  - Deleting a user cascades to delete the linked preference row.
  - One-to-one constraint ensures one preference row per user.

## Background jobs / async processing
- No Celery tasks, Django signals, or management commands are defined in this module.

## External integrations and dependencies
- Depends directly on:
  - `user.User` model.
  - Shared app base utilities:
    - `app.utils.views.BaseModelViewSet`
    - `app.utils.serializers.BaseModelSerializer`
- No third-party external service integrations are implemented in this module.

## Important settings, env vars, or operational assumptions
- No module-specific environment variables are referenced.
- Operational assumptions inferred from code:
  - Authentication is expected so `request.user` is meaningful for `/me`.
  - Access control for non-`/me` routes is governed by shared/global DRF/base viewset permissions, not app-local permission classes.

## Known caveats, edge cases, and design notes
- Open schema via serializer:
  - JSON fields accept arbitrary structures; there is no module-level schema validation for preference payload shape.
- Data ownership caveat (inferred from code):
  - `/me` endpoint is user-scoped and safe-by-construction.
  - Generic viewset routes use full queryset; whether users can read/write others' preferences depends on external permission/filter policy.
- Migration behavior:
  - Migration `0002` moves `task_filters`/`project_filters` out of `menu_preferences` when present and leaves reverse migration as no-op.

## Daily maintenance note
- Review and refresh this README regularly.
- We run a nightly script to help keep package/app READMEs updated, but this file must still be validated against real code whenever preference structure, ownership rules, or endpoint behavior changes.
