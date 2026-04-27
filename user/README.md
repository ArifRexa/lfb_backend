# `user` package

The user package is the identity and people layer of the platform. Everything
that needs to know *who someone is*, *what role they play*, and *how they sign
in* starts here.

## What this app is for

This app models the people who interact with the business:
- **Internal team members** (project managers, designers, production, photographers, warehouse, admins).
- **Business clients** that the agency serves.
- **Owners and super admins** who run the platform itself.

It also owns the **authentication surface** — logging in, resetting passwords,
JWT tokens — and the **addresses** tied to users for billing and shipping.

## What it actually does today

- Stores a single `User` record for every person in the system, internal or
  external, with name, email, phone, profile image, DOB, and role.
- Classifies users through a role system (Super Admin, Admin, Owner, Project
  Manager, Design Lead, Jr. Designer, Production Lead, Jr. Production, Sr./Jr.
  Photographer, Warehouse, Client, Other) and derives a reporting hierarchy
  from those roles.
- Supports a **self-referencing superior / subordinate** structure, so managers
  can see who reports to them without a separate org-chart model.
- Manages **access halts** (application pending, subscription expired, banned)
  with a reason description, so we can gate access without deleting accounts.
- Treats **clients as first-class users** via a `ClientUser` proxy model, and
  carries client-specific billing fields directly on the user record
  (retainer amount, billing type, tax value/type, service markup, Shopify
  inventory flags).
- Manages **addresses** per user, with separate billing vs. shipping flags and
  a single default for each type enforced at the database level.
- Exposes **authentication flows**: JWT token issue/refresh, password reset
  email, and password reset confirmation.
- Provides **account-facing endpoints**: list users, get the current user
  (`/me`), upload profile image, register a partial user, fetch a user’s
  subordinates, and list clients with their business-side fields.

## Where we are right now

- Core user model, roles, and authentication are **in place and in active use**
  across the rest of the platform.
- Client/business fields live on the user model today — this is working but is
  a known point of future cleanup as billing and client packages grow.
- An `AccessPolicy` model is scaffolded for future fine-grained ACLs
  (principal / action / resource / fields), but the platform is not yet
  enforcing permissions through it — role checks still drive authorization.
- Password reset flow (email + reset) is wired end-to-end with templates under
  `user/templates/user/email/`.
- Address management supports default billing and default shipping with
  database-level uniqueness constraints.

## What it connects to

- **`client`** — client-specific profiles and billing type choices extend what
  lives on `User`.
- **`project` / `purchase_order` / `billing`** — consume users for ownership,
  assignment, approvals, and invoicing.
- **`notification`** — delivers account and auth-related messages to users.
- **`integration`** — links external identities (e.g. Gmail, Slack) to internal
  users.

## What’s next / open threads

- Move client-specific commercial fields off `User` into the client profile to
  keep the user model focused on identity.
- Turn the scaffolded `AccessPolicy` into real permission enforcement and
  retire ad-hoc role checks where possible.
- Add email verification UX on top of the existing `email_verified_at` field.
- Formalize team membership (the `teams` serializer/view scaffolding exists but
  is not yet active).

<!-- AUTO:START -->
## Recent Changes (Last 24 Hours)
- No file changes in this package during the last 24 hours.

Last updated: 2026-04-24
<!-- AUTO:END -->
