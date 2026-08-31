# Integration Module (`integration`)

## Module purpose

`integration` is the boundary layer for third-party communication channels and ingestion pipelines.  
It integrates Slack (workspace/channel/message access), Gmail (OAuth or service-account inbox ingestion, threading, sender mapping, indexing, AI handoff), and Fireflies (meeting transcript webhook ingestion and follow-up processing).

## What this module owns

- External platform domain models:
  - Slack: `SlackAccount`, `SlackChannel`, `SlackMessage`, `ProjectSlackChannel`
  - Gmail: `GmailAccount`, `GmailEmail`, `EmailThread`, `SenderClientMapping`, `SenderProjectMapping`, `BillingEmail`, `ServiceAccountConfig`
  - Fireflies: `FirefliesMeeting`
- OAuth + API service clients for Slack and Gmail.
- Gmail push-watch and Pub/Sub webhook handling logic.
- Attachment download + asset persistence + email search indexing pipeline.
- Fireflies webhook processing and transcript fetch/parse flow.
- Integration API endpoints under `integration/urls.py`.
- Celery task orchestration for polling, webhook follow-up, and pipeline stages.

## Main data flow

- Slack flow:
  - User starts OAuth via `/slack/connect`, callback persists encrypted bot token in `SlackAccount`.
  - Channels are fetched live from Slack API; selected channel can be linked to a `Project` through `ProjectSlackChannel`.
  - Messages are fetched on demand or by scheduled tasks and stored in `SlackMessage`.
- Gmail flow:
  - OAuth or service-account mode is selected by settings (`GMAIL_AUTH_MODE`).
  - Sender mappings drive historical fetch and periodic fetch.
  - Emails are parsed, stored in `GmailEmail`, grouped into `EmailThread`, and auto-linked to client/project via mapping tables.
  - Full pipeline task can download attachments to `library.Asset`, index email content in Meilisearch, and queue AI processing.
  - Pub/Sub webhook receives Gmail history events and queues async processing.
- Fireflies flow:
  - Webhook receives meeting notification.
  - Async task fetches transcript via Fireflies GraphQL API and stores parsed meeting fields in `FirefliesMeeting`.
  - Follow-up task triggers order-intake AI processing.

## API endpoints and what each endpoint does

Base prefix is this app mount path (for example `/api/v1/integration`).

- Slack endpoints
  - `GET /slack/connect`: returns Slack OAuth URL with JWT-backed state.
  - `GET /slack/callback`: handles OAuth callback and redirects to frontend.
  - `GET /slack/workspaces`: lists active Slack workspaces for current user.
  - `POST /slack/disconnect/{workspace_id}`: soft-disconnect workspace.
  - `GET /slack/channels/{workspace_id}`: fetches live Slack channel list.
  - `POST /slack/connect-channel-to-project`: binds a Slack channel to a project after access check.
  - `GET /slack/project-channel/{project_id}`: returns current project-channel link.
  - `DELETE /slack/disconnect-project-channel/{project_id}`: soft-unlinks project-channel mapping.
  - `GET /slack/messages/{channel_id}`: returns stored channel messages.
  - `POST /slack/messages/fetch/{channel_id}`: fetches and stores latest messages immediately.
- Gmail endpoints
  - `GET /gmail/connect`: returns Gmail OAuth URL with JWT-backed state.
  - `GET /gmail/callback`: handles Gmail OAuth callback and redirects to frontend.
  - `GET /gmail/accounts`: lists active Gmail accounts (user accounts + service sentinel accounts).
  - `POST /gmail/disconnect/{email_address}`: revokes OAuth and soft-disconnects account.
  - `GET /gmail/connected/senders/{project_id}`: lists sender->project mappings for one project.
  - `GET /gmail/emails/{project_id}`: lists project-linked emails.
  - `GET /gmail/email/{email_id}`: returns full email details.
  - `POST /gmail/reprocess-email/{email_id}`: queues AI reprocessing for one email.
  - `GET /gmail/threads`: lists email threads with optional filters.
  - `GET /gmail/threads/{thread_id}`: thread details with nested emails.
  - `POST /gmail/threads/{thread_id}/link`: manually links thread to client/project.
  - `GET /gmail/sender-mappings`: lists sender-client and sender-project mappings.
  - `POST /gmail/sender-mappings/create`: creates/updates mappings and triggers sender backfill.
  - `DELETE /gmail/sender-mappings/{mapping_id}?type=client|project`: soft-deletes a mapping.
  - `POST /gmail/pubsub/webhook/`: public webhook endpoint for Gmail Pub/Sub notifications.
  - `GET /gmail/billing-emails`: billing processing history records.
  - `POST /gmail/process-billing-emails`: queues catch-up billing processing.
  - `POST /gmail/reprocess-billing-email/{billing_email_id}`: resets and requeues one billing record.
  - `GET /gmail/service-account/status`: service-account status snapshot.
  - `POST /gmail/service-account/setup-watch`: manual watch setup for service account config.
- Fireflies endpoints (legacy intake / action-item pipeline)
  - `POST /fireflies/webhook/`: public webhook that queues transcript fetch/processing.
  - `GET /fireflies/meetings`: lists stored meetings.
  - `GET /fireflies/meetings/{meeting_id}`: fetches meeting by `fireflies_id` or DB ID.
- **Fireflies Context Injection** (Bravo — separate from intake above; staff-only, under `ai_agents`)
  - Base: `/v1/ai-agents/fireflies-context/` (see `docs/august/2026-08-20-fireflies-context-frontend-integration.md`)
  - Suggestions, attach-link, dismiss, upload-markdown, injections list/detail/extract/scope/rematch/apply/retain, library list/search
  - Models: `FirefliesContextInjection`, `FirefliesMeetingParticipantIndex`, `FirefliesContextSuggestionDismissal` in `integration/models/fireflies_context.py`
  - Celery: `integration.index_fireflies_participants`, `integration.extract_fireflies_context_injection`

## Important models and relationships

- Slack models
  - `SlackAccount` (per-user workspace OAuth installation; encrypted token storage).
  - `SlackChannel` (per-account channel metadata and monitoring state).
  - `SlackMessage` (stored message payloads keyed by channel+timestamp).
  - `ProjectSlackChannel` (one-to-one project link to a Slack channel).
- Gmail models
  - `GmailAccount` (OAuth account credentials; watch state/history pointer).
  - `ServiceAccountConfig` (domain-wide delegation credentials + watch state).
  - `GmailEmail` (email content, metadata, linking fields, indexing/AI flags).
  - `EmailThread` (thread grouping with optional client/project linkage).
  - `SenderClientMapping` and `SenderProjectMapping` (auto-linking lookup tables).
  - `BillingEmail` (one-to-one billing processing state for a `GmailEmail`).
- Fireflies model
  - `FirefliesMeeting` (transcript text/json, summary/action metadata, processing state, optional project link).

## Background jobs / async processing

- Slack tasks:
  - `integration.fetch_slack_messages` for periodic fetch across active monitoring channels.
  - `integration.fetch_channel_messages` for single-channel fetch.
- Gmail tasks:
  - `integration.fetch_gmail_messages` periodic sender-based fetch.
  - `integration.fetch_emails_for_sender` (OAuth backfill).
  - `integration.fetch_emails_for_sender_service_account` (service-account backfill).
  - `integration.process_gmail_pubsub_notification` / `integration.process_service_account_pubsub`.
  - `integration.process_new_email_pipeline` (attachments + indexing + AI queue).
  - `integration.process_email_with_ai` (task + sales-order agents).
  - `integration.process_billing_for_email`, `integration.process_pending_billing_emails`.
  - `integration.retry_failed_attachments`, `integration.retry_all_failed_attachments`.
  - `integration.renew_gmail_watches`.
- Fireflies tasks:
  - `integration.process_fireflies_webhook`.
  - `integration.process_fireflies_transcript`.
  - `integration.process_order_intake`.

## External integrations and dependencies

- Slack Web API (OAuth, channel list/info/access, history, post message).
- Gmail API + Google OAuth + Google Workspace service account delegation.
- Google Cloud Pub/Sub push delivery to Gmail webhook endpoint.
- Fireflies GraphQL API for transcript retrieval.
- `library` app for attachment storage as `Asset`.
- Meilisearch index `email_messages` for email retrieval/search.
- AI agents (`ai_agents`) for task creation, sales order intake, and meeting order intake.
- `billing` service for invoice/billing extraction from processed email attachments.

## Important settings, env vars, or operational assumptions

- Slack settings:
  - `SLACK_CLIENT_ID`, `SLACK_CLIENT_SECRET`, `SLACK_REDIRECT_URI`
  - `SLACK_ENCRYPTION_KEY` (used for both Slack and Gmail token encryption utility)
- Gmail settings:
  - `GMAIL_CLIENT_ID`, `GMAIL_CLIENT_SECRET`, `GMAIL_REDIRECT_URI`
  - `GMAIL_AUTH_MODE` (`oauth` or `service_account`)
  - `GMAIL_INTEGRATION_MODE` (`pubsub` or `polling`)
  - `GMAIL_PUBSUB_TOPIC`
  - `GMAIL_SERVICE_ACCOUNT_FILE`, `GMAIL_DELEGATED_USER`
  - `GMAIL_WEBHOOK_BASE_URL` (used operationally by commands/checks)
- Fireflies settings:
  - `FIREFLIES_API_KEY`
  - optional `FIREFLIES_WEBHOOK_SECRET`
- Search settings/deps:
  - `MEILISEARCH_URL`, `MEILI_MASTER_KEY`, `OPENAI_API_KEY`
- Frontend redirect assumption:
  - `FRONTEND_URL` expected for OAuth callback redirection.

## Known caveats, edge cases, and design notes

- Inferred from code: public webhook endpoints (`/gmail/pubsub/webhook/`, `/fireflies/webhook/`) intentionally allow unauthenticated access; deploy behind strict network and endpoint controls.
- Inferred from code: Fireflies signature helper exists (`FirefliesService.verify_signature`) but webhook view does not currently enforce signature validation.
- Inferred from code: `FirefliesViewSet.webhook` computes `mapped_event_type` but queues task without using it.
- Gmail webhook intentionally returns HTTP 200 even on internal processing errors to avoid Pub/Sub retries.
- Service-account sentinel `GmailAccount` records are auto-created for delegated inbox handling; they are not user-authenticated OAuth accounts.
- `integration/tasks.py` uses explicit event-loop creation inside Celery tasks for async services; failures in loop lifecycle can affect task execution on some worker setups.
- `integration/tests.py` is placeholder-only; automated test coverage for these pipelines is effectively absent in-module.
- `integration/models.py` and root `integration/views.py` are placeholders; real implementations live under `integration/models/*` and `integration/views/*`.

## Daily maintenance note

This README should be reviewed and refreshed regularly.  
A nightly script runs to help keep package/app README files updated, but this file still must be validated against the actual code whenever major logic or integration behavior changes.
