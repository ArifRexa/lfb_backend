# learning Module (`learning`)

## Module purpose
This module manages learning lessons and assignment relationships between lessons and users, including lesson-linked file assets via the shared library app.

## What this module owns
- Learning models:
  - `Lesson`
  - `UserLessonAssignment` (through model for lesson-user assignment + completion timestamp)
- Learning API:
  - `LessonViewSet` CRUD routes.
  - Custom lesson assets endpoint.
- Admin integration:
  - Lesson admin with inline library assets.
- Data schema evolution:
  - Initial learning tables + user linkage fields via migrations.

## Main data flow
- Lesson CRUD:
  - Exposed via `LessonViewSet` using `LessonSerializer`.
- Assignment data:
  - `Lesson.assigned_to` is many-to-many through `UserLessonAssignment`.
  - Completion state per assignment is tracked in `completed_at`.
- Lesson assets:
  - `Lesson` has a `GenericRelation` to `library.Asset`.
  - `GET /lessons/{id}/assets/` returns related assets through `AssetSerializer`.

## API endpoints and what each endpoint does
Router base:
- `/lessons/` (`LessonViewSet`)

Standard viewset endpoints:
- List/retrieve/create/update/delete lessons (provided by `BaseModelViewSet`/ModelViewSet behavior).

Custom action:
- `GET /lessons/{id}/assets/`
  - Returns paginated assets attached to that lesson through generic relation.

## Important models and relationships
- `Lesson` (`NameModelMixin`-based)
  - Core fields: `name`, `description`, `instructor`, `is_subordinates`.
  - Assignment relation: `assigned_to` M2M to `user.User` via `UserLessonAssignment`.
  - Asset relation: generic relation to `library.Asset` (`related_query_name="lessons"`).
- `UserLessonAssignment`
  - FK `user`, FK `lesson`, optional `completed_at`.
  - Acts as explicit join table and progress marker for completion time.
- Cross-app dependencies:
  - `user.User` for instructor/assignees.
  - `library.Asset` for lesson attachments.

## Background jobs / async processing
- No Celery tasks, Django signals, or management commands are defined in this module.

## External integrations and dependencies
- Depends on shared app infrastructure:
  - `app.utils.mixins.models.NameModelMixin`
  - `app.utils.views.BaseModelViewSet`
  - `app.utils.serializers.BaseModelSerializer`
- Depends on:
  - `user` app for users.
  - `library` app for asset relation and asset serialization.

## Important settings, env vars, or operational assumptions
- No module-specific environment variables are referenced.
- Operational assumptions inferred from code:
  - Authentication/authorization behavior is governed by global/base API policy (no app-local permission classes in this module).
  - Assignment propagation logic for `is_subordinates` is not implemented in this app code; if needed, it must exist elsewhere.

## Known caveats, edge cases, and design notes
- `is_subordinates` is descriptive only in current module:
  - The flag exists on `Lesson`, but no model/view logic in this app auto-assigns instructor subordinates.
- Completion semantics are minimal:
  - `completed_at` exists, but no dedicated API endpoint in this module marks completion; clients must update assignment records through broader ORM/admin flows.
- API scope caveat (inferred):
  - `LessonViewSet.queryset = Lesson.objects.all()` with no app-local audience filtering; effective visibility depends on global permissions/filtering rules.
- Test coverage is currently placeholder (`tests.py` contains no assertions).

## Daily maintenance note
- Review and refresh this README regularly.
- We run a nightly script to help keep package/app READMEs updated, but this file must still be validated against real code whenever lesson assignment rules, access control, or asset-link behavior changes.
