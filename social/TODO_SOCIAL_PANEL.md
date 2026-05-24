# Social Panel — Operator / Setup TODO

Everything code-level (models, OAuth, publishing, metrics, portal endpoints)
is implemented. This file lists only the things the agent can't do for you —
DB migration application, external provider config, env vars, Celery beat
registration, and the few tests that are worth running before launch.

Status legend: `[ ]` not done · `[~]` partial · `[x]` done

---

## 1. Database — apply the migration

The migration file `social/migrations/0016_metaaccount_metapage_tiktokaccount_and_more.py`
is generated but not applied (your local Postgres wasn't reachable from the
agent's shell).

- [ ] Start your local Postgres (or point at staging) and run:
      ```bash
      python manage.py migrate social
      ```
- [ ] Verify in Django admin that `MetaAccount`, `MetaPage`, `TikTokAccount`,
      and `ClientSocialAccount` show up under the "Social" app section.
      (Admin registrations not yet added — see §6 below.)

---

## 2. Environment variables

Add these to your real `.env` (the `.env.example` is already updated):

- [ ] `META_APP_ID` — from <https://developers.facebook.com/apps>
- [ ] `META_APP_SECRET` — same place, "App Secret".
- [ ] `META_REDIRECT_URI` — for prod: `https://YOUR_API_HOST/api/social/social_accounts/meta/callback/`
- [ ] `META_GRAPH_API_VERSION` — leave default `v21.0` unless Meta forces an upgrade.
- [ ] `TIKTOK_CLIENT_KEY` — from <https://developers.tiktok.com/>
- [ ] `TIKTOK_CLIENT_SECRET` — same place.
- [ ] `TIKTOK_REDIRECT_URI` — for prod: `https://YOUR_API_HOST/api/social/social_accounts/tiktok/callback/`
- [ ] `SOCIAL_OAUTH_FRONTEND_REDIRECT` — where the user lands after OAuth completes.
      Default: `${FRONTEND_URL}/social/settings`.
- [ ] Confirm `SLACK_ENCRYPTION_KEY` is set (we reuse it for Meta + TikTok tokens).
      Generate one with `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`
      if it isn't already.

---

## 3. Meta (Facebook + Instagram) developer console

- [ ] **Create / pick an app**: Business type, with Facebook Login and
      Instagram Graph API products added.
- [ ] **Add OAuth redirect URI**: paste exactly the `META_REDIRECT_URI`
      value(s) — one per environment (dev, staging, prod).
- [ ] **Request these permissions for App Review**:
      `pages_show_list`, `pages_read_engagement`, `pages_manage_posts`,
      `pages_manage_metadata`, `read_insights`, `instagram_basic`,
      `instagram_content_publish`, `instagram_manage_insights`,
      `business_management`.
- [ ] **Business Verification**: required before App Review. Allow ~5–10
      business days.
- [ ] **Add test users** to the app (Roles → Test Users) so you can exercise
      the full flow before review is complete.
- [ ] **Confirm IG accounts are "Business" or "Creator"** and linked to a
      Facebook Page — personal IG accounts cannot publish via API.

---

## 4. TikTok developer portal

- [ ] **Register an app** at <https://developers.tiktok.com/>.
- [ ] **Enable Login Kit** and request scopes: `user.info.basic`,
      `user.info.profile`, `user.info.stats`, `video.list`,
      `video.upload`, `video.publish`.
- [ ] **Apply for the Content Posting API** if you want direct-to-feed
      publishing. Sandbox apps can only do inbox uploads (creator has to
      tap "Post" in TikTok). Approval can take weeks.
- [ ] **Add OAuth redirect URI** matching `TIKTOK_REDIRECT_URI`.
- [ ] Note: TikTok analytics (`view_count`, etc.) needs the
      `research.adlib.basic` / Business API tier — without it, the
      metrics ingestion will succeed but return zeros for some fields.
      Track this if engagement numbers look wrong.

---

## 5. Wire URL routes into the root URLconf

Right now `social.urls.urlpatterns` is mounted somewhere (verify in
`app/urls_api.py` or root `app/urls.py`). The new portal patterns live
in `social.urls.urlpatterns_portal`.

- [ ] Find your portal URL include (typically `path("api/portal/", ...)`)
      and add:
      ```python
      from social.urls import urlpatterns_portal as social_portal_urls
      urlpatterns += [path("api/portal/", include(social_portal_urls))]
      ```
- [ ] Confirm `GET /api/social/social_accounts/connect/?provider=meta&client_id=1`
      returns a Facebook OAuth URL in dev (after env vars are set).

---

## 6. Django admin registrations (optional but useful)

`social/admin.py` is empty. Worth registering the new models so support
can inspect tokens-by-status / disconnect from admin:

- [ ] Add `admin.site.register(MetaAccount)`, `MetaPage`, `TikTokAccount`,
      `ClientSocialAccount` to `social/admin.py`. Hide `access_token`,
      `page_access_token`, `refresh_token` (they're encrypted blobs that
      shouldn't be displayed even to staff).

---

## 7. Celery beat schedule

Two new beat entries should be added to `CELERY_BEAT_SCHEDULE` in
`app/settings.py`:

- [ ] **Metrics ingestion** — daily 6 AM CT:
      ```python
      "social-ingest-metrics-daily": {
          "task": "social.tasks.ingest_performance_metrics",
          "schedule": crontab(hour=6, minute=0),
      },
      ```
- [ ] **Scheduled publishing** — every 5 minutes:
      ```python
      "social-publish-due-content": {
          "task": "social.tasks.publish_due_content_items",
          "schedule": crontab(minute="*/5"),
      },
      ```
- [ ] **(Optional, when ready)** the four other tasks defined in
      `social/tasks.py`: `generate_weekly_narratives`,
      `generate_monthly_insights`, `monday_ready_check`,
      `monitor_shoot_prep`.

---

## 8. End-to-end smoke test (after §1–§5)

In rough order:

- [ ] Hit `GET /api/social/social_accounts/connect/?provider=meta&client_id=<a_client>`
      → expect `authorization_url` in response.
- [ ] Open that URL in the browser, complete OAuth with a test user.
- [ ] After callback, `GET /api/social/social_accounts/?client_id=<a_client>`
      should show a `meta` entry with at least one page.
- [ ] `POST /api/social/social_accounts/select/`
      body `{"client_id": <id>, "provider": "instagram", "meta_page_id": <page_id>}`
      → 200 with the new link.
- [ ] Create a `ContentItem` for that client with `platform=ig_grid`,
      a deployable image URL on the linked `Concept.final_asset`.
- [ ] `POST /api/social/content-items/<id>/deploy/` (empty body) →
      expect `202 Accepted` with `task_dispatched: true`.
- [ ] Watch celery_worker logs: the publish task should hit IG, write
      `deployed_platform_id` + `deployed_asset_url`, and transition to
      `deployed` (which fires the existing Slack ping + ClientFeed entry).
- [ ] Trigger the metrics ingestion manually:
      `python manage.py shell -c "from social.tasks import ingest_performance_metrics; print(ingest_performance_metrics())"`
      → expect a row in `PerformanceMetric` linked to that ContentItem.

---

## 9. Known gaps / future work (not blocking launch)

These are deliberate scope cuts:

- [ ] **Meta webhooks** for real-time comment/mention events. Polling is
      fine for MVP; add `integration/views/meta.py` webhook receiver later.
- [ ] **TikTok chunked upload** (`FILE_UPLOAD` source mode). Today we use
      `PULL_FROM_URL` which requires the asset to be at a publicly-reachable
      URL. Most of your library is on S3/Wasabi/Backblaze — should "just
      work" but verify the buckets serve unauthenticated GETs (or pre-sign).
- [ ] **YouTube Shorts** publishing. Model + platform choice exist
      (`yt_short`) but no service yet.
- [ ] **Disconnect-on-Meta-side**: today our `DELETE meta/{id}` only soft-
      disables our DB row. The user still sees the LFB app in their Meta
      "Business Integrations" until they remove it manually. Adding a call
      to `DELETE /me/permissions` on the Graph API would fix this.
- [ ] **TikTok refresh-token rotation job**: refresh tokens slide for ~1
      year on use, but accounts that don't publish for a year will be
      disconnected silently. Worth a weekly beat task that calls
      `get_valid_access_token(account, force_refresh=True)` for accounts
      whose `refresh_token_expires_at` is < 30 days out.
- [ ] **Admin registrations** (see §6).
- [ ] **Tests**. None added yet — the OAuth + publishing layer is the
      kind of code that genuinely benefits from VCR/cassettes against the
      Graph API. Recommend a `social/tests/test_meta_oauth.py` and
      `test_publishing.py` once you start onboarding real clients.

---

## File map (for your reference)

Code added this session:

```
social/
├── constants.py                          # added SocialProviderChoices + PLATFORM_TO_PROVIDER
├── models.py                             # added MetaAccount, MetaPage, TikTokAccount, ClientSocialAccount
├── serializers.py                        # added Meta/TikTok/ClientSocialAccount serializers
├── tasks.py                              # publish_content_item + publish_due_content_items + real metrics dispatch
├── urls.py                               # registered social_accounts viewset + urlpatterns_portal
├── migrations/0016_metaaccount_metapage_tiktokaccount_and_more.py  # ⚠️ run migrate
├── TODO_SOCIAL_PANEL.md                  # this file
├── services/
│   ├── __init__.py
│   ├── meta_oauth.py                     # OAuth + page discovery
│   ├── meta_publishing.py                # IG reel/carousel/story/grid + FB post/story
│   ├── meta_metrics.py                   # IG + FB insights
│   ├── tiktok_oauth.py                   # OAuth + user info
│   ├── tiktok_tokens.py                  # refresh-if-needed helper
│   ├── tiktok_publishing.py              # video publish via PULL_FROM_URL
│   └── tiktok_metrics.py                 # video query stats
├── utils/
│   ├── __init__.py
│   └── encryption.py                     # re-exports integration.utils.encryption
└── views/
    ├── __init__.py                       # registers social_accounts
    ├── content.py                        # deploy() now dispatches the Celery publish task
    ├── portal.py                         # 4 new portal_social_accounts_* endpoints
    └── social_accounts.py                # internal-staff connect/list/disconnect ViewSet
```

Settings/env:

```
app/settings.py    # META_*, TIKTOK_*, SOCIAL_OAUTH_FRONTEND_REDIRECT
.env.example       # documented all of the above
```
