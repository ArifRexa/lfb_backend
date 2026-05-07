# User Module (`user`)

## Module Purpose

The `user` module is the identity and account-management layer for the backend. It owns:

- core user authentication identity (`AUTH_USER_MODEL`),
- role hierarchy and reporting relationships,
- user address book records,
- public auth flows for password reset and JWT token issuance.

It is a foundational dependency for most other apps that reference account ownership, assignees, clients, and approvers.

## What This Module Owns

- Models:
  - `User` (custom auth model),
  - `ClientUser` (proxy model filtering role=`client`),
  - `Address`,
  - `AccessPolicy` (ACL scaffold model in `models/acl.py`).
- User/account API surfaces:
  - `UserViewSet`,
  - `AddressViewSet`,
  - `AuthViewSet`.
- Serializers for user CRUD, public profile info, image upload, partial registration, password reset, and address CRUD.
- Filters:
  - `UserFilterSet`,
  - `AddressFilterSet`.
- Bootstrap command:
  - `python manage.py setup` seeds user hierarchy and merch catalog.

## Main Data Flow

- **User CRUD and listing**
  - `UserViewSet` uses `UserSerializer` by default and action-specific serializers for list/me/clients/upload-image/partial-registration.
  - Passwords are hashed in serializer validation (`make_password`) before persistence.
- **Partial registration flow**
  - `POST /users/partial-registration/` creates inactive users with `access_halt_reason=application_pending`.
  - After creation, admin/staff recipients (`notify_on_user_reg=True`) are emailed.
- **Password reset flow**
  - `POST /auth/send-reset-password-email/` resolves user by username/email, generates token+uid, renders selected email template, and sends reset link.
  - `POST /auth/reset-password/` validates token+uid and updates password via `set_password`.
- **Address flow**
  - `AddressViewSet` manages address records linked to users.
  - DB-level unique constraints enforce one default billing and one default shipping address per user.

## API Endpoints And What Each Endpoint Does

Routes are under `/api/v1/user/` (mounted from `app/urls_api.py`).

- **Users (`UserViewSet`)**
  - `GET /users/` list users (filtered/searchable).
  - `POST /users/` create user.
  - `GET /users/{id}/` retrieve user.
  - `PUT/PATCH /users/{id}/` update user.
  - `DELETE /users/{id}/` delete user.
  - `GET /users/me/` current authenticated user payload.
  - `PUT /users/{id}/upload-image/` upload/update profile image (multipart).
  - `POST /users/partial-registration/` unauthenticated lightweight registration endpoint.
  - `GET /users/{id}/subordinates/` paginated direct reports.
  - `GET /users/clients/` paginated client-focused list (cached 5 minutes).
- **Addresses (`AddressViewSet`)**
  - Full CRUD on `/addresses/` with filtering/search/order support.
- **Auth (`AuthViewSet`)**
  - `POST /auth/send-reset-password-email/` sends reset email.
  - `POST /auth/reset-password/` resets password with token+uid.
- **JWT**
  - `POST /auth/token/` obtain access/refresh token pair.
  - `POST /auth/token/refresh/` refresh access token.

Note: `TeamViewSet` exists in code but router registration is commented out, so team endpoints are currently inactive.

## Important Models And Relationships

- `User`
  - Custom auth model (`USERNAME_FIELD=email`, unique username+email, role, superior hierarchy, access-halt fields).
  - Includes client-commercial fields (`billing_type`, `retainer_amount`, `tax_*`, `service_markup_*`, Shopify flags).
  - `clean_is_shopify_inventory` enforces `shopify_store_code` when Shopify inventory flag is true.
- `ClientUser`
  - Proxy model over `User`; save() forces role to `client`.
- `Address`
  - FK to `User` with billing/shipping flags and default flags.
  - Unique constraints:
    - one `is_default_billing_address=True` per user,
    - one `is_default_shipping_address=True` per user.
- `AccessPolicy` (ACL scaffold)
  - Stores principal/action/resource/field arrays with wildcard semantics.
  - Present but not wired into request permission enforcement in this module.

## Background Jobs / Async Processing

- No Celery tasks or signal handlers are defined in this module.
- Side effects are synchronous:
  - password-reset email send,
  - admin-notification email on partial registration,
  - setup command seeding users/catalog.

## External Integrations And Dependencies

- Django auth stack (`AbstractBaseUser`, `PermissionsMixin`, `UserManager` inheritance).
- DRF + SimpleJWT for token endpoints.
- Custom email backend from project settings is used implicitly by `send_mail`.
- Imports billing type enum from `client.constants` and seeds merch catalog via `project.management.catalog_seed`.
- Admin action for `ClientUser` triggers inventory sync through `inventory.Product.sync_shopify_inventory_for_client`.

## Important Settings, Env Vars, Or Operational Assumptions

- `AUTH_USER_MODEL` must remain `user.User`.
- Password-reset links use `APP_FRONTEND_BASE_URL` and email sender uses `DEFAULT_FROM_EMAIL`.
- Partial registration notification email assumes user model has `notify_on_user_reg` and admin/staff roles configured.
- Image uploads are converted to WEBP through shared `convert_to_webp` utility in model clean hook.

## Known Caveats, Edge Cases, And Design Notes

- Inferred from code: `TeamViewSet` references fields like `user_role`/`full_name` and role `HOST` not present in current `User` model/constants; this path appears stale and is not routed.
- Inferred from code: `generate_username()` in `user/utils.py` uses an empty `patterns` list and would fail if called; currently unused in active flow.
- `get_password_reset_token_for_email_or_username` raises validation error for unknown users, but view returns a generic success-style message only when serializer succeeds; behavior is not fully “silent” for nonexistent users.
- `User.is_password_set` checks `self.password != ""`; Django hashed-password semantics may make this less meaningful than checking unusable-password state.
- `UserFilterSet.filter_superior` currently ignores the provided superior ID and applies a broad role filter (temporary simplification comment in code).
- `UserViewSet.get_clients` uses cached response for 5 minutes; recent client changes may appear delayed.

## Daily Maintenance Note

This README should be reviewed and refreshed regularly. A nightly script updates package/app README files, but this document should still be validated against the real code whenever auth logic, user model fields, role rules, or API behavior changes.
