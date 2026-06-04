# `social` app — S-workstream

## What this app is

The S-workstream needs ~11 new database models, ~30 API endpoints, a daily metrics ingestion job, 4 Bravo behaviors, and ~10 frontend route stubs.

This app covers most of the BE plumbing. The remaining work is wiring to Scout's existing infrastructure (Slack notifications, Bravo Claude API, DocuSign service, the client portal shell) — each of those is flagged with `ADAPT` comments in the code.

## Files

### Backend (Django)

| File | Purpose |
|---|---|
| `models.py` | All 11 Django models. Adjust `client.Client` and `user.User` import paths if needed. |
| `status_machines.py` | Transition helpers for Concept, ConceptBatch, Shoot, ContentItem, StaticDesignBrief. All side effects (Slack pings, downstream object creation) live here. This is the business logic layer. |
| `admin.py` | Django admin registration for every model. Includes inlines for ShootCrew + ShootChecklistItem. Useful for manually inspecting data during development. |
| `serializers.py` | DRF serializers — internal versions + portal-safe versions (subset of fields exposed to client). The portal-safe versions matter — never let raw payloads or internal fields leak to client. |
| `views/concepts.py` | Concept + ConceptBatch viewsets. Includes `send_to_client` action (the moment a batch becomes visible to the client). |
| `views/shoots.py` | Shoot + ShootChecklistItem viewsets. Enforces the 3-shoots/week ceiling server-side. |
| `views/content.py` | ContentItem + DateChangeRequest viewsets. Approve/decline actions on date change requests. |
| `views/performance.py` | Performance summary (S4) + portfolio summary (S9). Aggregates PerformanceMetric rows. |
| `views/design_briefs.py` | StaticDesignBrief viewset with start/submit/deliver/decline/request_revision actions. Mariel's workflow. |
| `views/portal.py` | Client-facing portal endpoints (S1-S5 power). No separate auth — uses F-workstream portal session. |
| `urls.py` | URL routing. Splits internal (`/api/social/`) from portal (`/api/portal/`). |
| `tasks.py` | Celery tasks: daily metric ingestion, Monday Ready Check, weekly narratives, monthly insights, hourly shoot prep monitor. |
| `notifications.py` | Slack notification helpers. Wraps existing D11 infrastructure. |
| `bravo_prompts.py` | The 4 Bravo prompt templates + helper functions. Sabbir owns this. Pressure-test his comprehension before he starts (see BUILD_GUIDE.md §4). |
| `seed_data.py` | Test data for Hattie B's — 5 concepts in various states, 1 batch, 1 shoot, 5 content items, 1 design brief, 3 library concepts. Run via `python manage.py shell` and import `social.seed_data`. |

### Frontend (TypeScript / React)

| File | Purpose |
|---|---|
| `api_client.ts` | TypeScript API client with full type definitions for all 10 surfaces. Both internal (`socialApi`) and portal (`portalSocialApi`). |
| `frontend_routes.tsx` | Route stubs. Client portal routes wrap inside `PortalShell` + `RequireSocialContract`. Internal routes wrap inside `MainShell`. |

---

## Paste order

This order matters — dependencies flow downward.

1. `models.py` → migrate
2. `status_machines.py`, `notifications.py`, `bravo_prompts.py` (helpers used by views)
3. `admin.py` (so you can manually inspect data)
4. `seed_data.py` → run to create test data
5. `serializers.py`
6. `views/*.py`
7. `urls.py` → wire into root URL conf
8. `tasks.py` → register with Celery beat
9. FE: `api_client.ts` → into `src/api/social.ts`
10. FE: `frontend_routes.tsx` → into router

After step 4, you should be able to log into Django admin and see Hattie B's test data. After step 7, hitting `GET /api/social/concepts/` should return that data.

---

## What's NOT in scaffold

These are the parts you genuinely have to build for Scout's specific environment:

- **Page components themselves** (the actual UI of S1-S10). These are mockup-driven; build per `_mockups/`.
- **DocuSign integration plumbing** beyond the webhook signature stub. Use Scout's existing DocuSign module if one exists.
- **Platform API clients** (IG Graph, FB Pages, TikTok for Business). The ingestion task in `tasks.py` has a `_fetch_platform_metrics()` stub — wire to your actual API clients.
- **Bravo (Claude API) call infrastructure**. `bravo_prompts.py` has a `_call_bravo()` stub — wire to your existing Bravo infrastructure (D4 framework).
- **Slack notification service**. `notifications.py` has a `notify_slack_social()` stub — wire to your existing D11 Slack service.

All ADAPT-marked spots flag exactly where you need to wire to your project's existing infrastructure.

---

## A note on status transitions

The `status_machines.py` file is the most business-logic-heavy file in the scaffold. It encodes things like:

- A Concept can only move from `scoped` to `preview_ready` if it has a preview asset
- When a Concept hits `selected`, if its format is carousel/static, auto-generate a StaticDesignBrief for Mariel
- When a Shoot transitions to `captured`, all its `selected` concepts auto-move to `captured` too
- When a ContentItem hits `deployed`, write a ClientFeed entry so the client portal "From LFB" stream picks it up

If you change a status transition, change the business rule. Don't add new statuses without checking that the side effects still make sense. When in doubt, ping Andy.
