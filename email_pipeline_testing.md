# Email Pipeline Testing Guide

**Who this is for:** Developers who need to test the email processing pipeline after Gmail fetch — without sending real emails or waiting for Pub/Sub.

**What it tests:** Everything that happens after an email arrives in our inbox:
- Saving the email to the database
- Downloading and storing attachments as Assets
- Indexing the email in Meilisearch
- Running the AI agents (Task agent, Sales Order agent)

---

## Background — What Is This?

When a real email arrives from Gmail, the system does this:

```
Gmail sends Pub/Sub notification
    → webhook receives it
    → fetches email from Gmail API
    → stores GmailEmail in database
    → process_new_email_pipeline_task (Celery)
        ├── downloads attachments → saves as Assets
        ├── indexes email in Meilisearch
        └── process_email_with_ai_task (Celery)
                ├── Task Agent     → creates project tasks
                └── Sales Order Agent → creates sales orders
```

The `inject_test_email` command **skips the first three steps** (Pub/Sub, webhook, Gmail API) and starts directly at "store GmailEmail in database", then runs the full Celery pipeline from there. This means you can test your processing code changes instantly, without needing a real email to arrive.

---

## Prerequisites

Before running any test, make sure:

1. **You are in the project root directory** (where `manage.py` lives)
2. **Database migrations are up to date:**
   ```bash
   uv run python manage.py migrate
   ```
3. **At least one active Gmail account exists in the database.** Check with:
   ```bash
   uv run python manage.py check_gmail
   ```
   You should see a line like `OK account: inbox@yourcompany.com`

4. **Know your Project ID and Client ID** (if you want to test AI agents). Find them in the Django admin or ask your team lead.

---

## Run Modes

The command has three modes. Pick based on your situation:

| Mode | Flag | When to use |
|------|------|-------------|
| **Sync** | `--sync` | Celery worker not running. Runs everything inline. Easiest for debugging. |
| **Wait** | `--wait` | Celery worker IS running. Queues tasks normally, then waits up to 2 minutes for results. |
| **Fire & forget** | _(no flag)_ | Celery worker IS running. Just queues the task and returns. Check Celery logs for results. |

> **Tip for local development:** Always use `--sync` unless you are specifically testing Celery task routing.

---

## Test 1 — Basic Smoke Test (No Attachments, No AI)

This verifies the email is stored correctly and Meilisearch indexing works.

```bash
uv run python manage.py inject_test_email --sync
```

**What you should see:**
```
=================================================================
  Gmail Post-Fetch Pipeline Test
=================================================================

[ Gmail Account ]
  ✓ account: inbox@yourcompany.com (id=1)

[ Project ]
  ! No --project-id given. AI agent steps will be SKIPPED.

[ Creating fake GmailEmail ]
  ✓ GmailEmail id=42 created
    message_id : FAKE_3A7B1C2D4E5F6A7B
    from       : Test Vendor <billing@testvendor.com>
    subject    : [TEST] Invoice #TEST-001

[ Running pipeline (synchronous) ]
  → process_new_email_pipeline_task ...
  ✓ pipeline done in 1.2s
    status: success
    email_id: 42
    attachments_saved: 0
    indexed: True
    ai_queued: False

[ Final DB state ]
  id                  : 42
  processing_status   : pending
  is_processed_by_ai  : False
  is_indexed          : True       ← Meilisearch indexing worked
  attachments_metadata: 0 record(s)
  Admin: /admin/integration/gmailemail/42/change/
```

**What to check:**
- `is_indexed: True` — Meilisearch indexing worked
- No error messages in the output
- The email appears in Django admin at the URL shown

---

## Test 2 — With a PDF Attachment

This tests attachment handling. The command creates a real minimal PDF file, saves it as an Asset, and wires it into the email's metadata — exactly as it would look after a real attachment download.

```bash
uv run python manage.py inject_test_email --with-pdf --sync
```

**What you should see** (extra section):
```
[ Injecting dummy PDF attachment ]
  ✓ Asset id=15 — test_invoice_3a7b1c2d.pdf (441 bytes)
    attachments_metadata pre-populated. Pipeline attachment-download step will be skipped.

[ Final DB state ]
  ...
  attachments_metadata: 1 record(s)
    - test_invoice_3a7b1c2d.pdf | asset_id=15 | mime=application/pdf
```

**What to check:**
- `attachments_metadata` has 1 record with a valid `asset_id`
- The asset appears in Django admin under Library > Assets

> **Why "attachment-download step will be skipped"?**
> The pipeline's download step calls the Gmail API using the email's `message_id`. Since our fake email has a fake `message_id`, that call would fail. Instead, we pre-populate the attachment metadata directly so the pipeline can proceed. All steps after the download (Meilisearch, AI) see the data exactly as they would with a real attachment.

---

## Test 3 — With AI Agents (Task Agent + Sales Order Agent)

This tests the full pipeline including both AI agents. You need a real Project ID from the database.

```bash
uv run python manage.py inject_test_email \
    --project-id 5 \
    --with-pdf \
    --sync
```

With a client too (enables the Sales Order agent):

```bash
uv run python manage.py inject_test_email \
    --project-id 5 \
    --client-id 3 \
    --with-pdf \
    --sync
```

**What you should see:**
```
[ Running pipeline (synchronous) ]
  → process_new_email_pipeline_task ...
  ✓ pipeline done in 1.4s
    status: success
    email_id: 43
    indexed: True
    ai_queued: True       ← AI task was queued (in --sync mode we run it next)

  → process_email_with_ai_task ...
  ✓ AI task done in 8.3s
    status: success
    task_agent_success: True
    sales_order_agent_success: True

[ Final DB state ]
  processing_status   : completed
  is_processed_by_ai  : True
  ai_processing_result:
    task_agent   success=True  tasks_created=2
    sales_agent  success=True  skipped=False
```

**What to check:**
- `processing_status: completed`
- `is_processed_by_ai: True`
- `task_agent success=True` — tasks were created in the project
- Check the project in the app — new tasks should appear

---

## Test 4 — Custom Email Content

Use your own subject, sender, and body to test how your AI agents handle specific email content.

```bash
uv run python manage.py inject_test_email \
    --sender "client@acmecorp.com" \
    --sender-name "John Smith" \
    --subject "Request: Need 3 logo variations by Friday" \
    --body "Hi team, we need 3 logo variations for the rebrand. Please prioritize this." \
    --project-id 5 \
    --sync
```

This is useful when you want to check: **"Does the AI agent correctly create tasks from this specific email content?"**

---

## Test 5 — Test via Real Celery (Closest to Production)

Use this when you want to verify the tasks route correctly through the actual Celery worker — not just inline execution.

**First, make sure your Celery worker is running in another terminal:**
```bash
uv run celery -A app worker --loglevel=INFO
```

**Then run the test with `--wait`:**
```bash
uv run python manage.py inject_test_email \
    --project-id 5 \
    --client-id 3 \
    --with-pdf \
    --wait
```

The command queues the task normally and then polls every 2 seconds until the task finishes (up to 2 minutes), then prints the final DB state.

---

## All Available Options

```
--account EMAIL      Which Gmail account to use (email address).
                     Default: first active account in DB.

--sender EMAIL       Sender email address.
                     Default: billing@testvendor.com

--sender-name NAME   Sender display name.
                     Default: Test Vendor

--subject TEXT       Email subject line.
                     Default: [TEST] Invoice #TEST-001

--body TEXT          Plain-text email body.
                     Default: a basic invoice message

--with-pdf           Create a real minimal PDF Asset and pre-populate
                     the email's attachments_metadata.

--project-id ID      Link the email to this project.
                     Required for AI agent steps to run.

--client-id ID       Link the email to this client.
                     Required for the Sales Order Agent to run.

--sync               Run the pipeline inline (no Celery worker needed).
                     Best for local development and debugging.

--wait               Queue via Celery and wait up to 2 minutes for result.
                     Celery worker must be running.
```

---

## Reading the Output

After every run the command prints **Final DB state**. Here is what each field means:

| Field | What it tells you |
|-------|-------------------|
| `processing_status` | `pending` = AI not run yet, `completed` = AI finished, `failed` = AI crashed |
| `is_processed_by_ai` | `True` = AI agents ran successfully |
| `is_indexed` | `True` = email is searchable in Meilisearch |
| `attachments_metadata` | List of attachments with their Asset IDs |
| `task_agent success` | `True` = Task agent created/updated tasks without errors |
| `sales_agent success` | `True` = Sales Order agent ran, `skipped=True` = no client linked |
| Admin URL | Direct link to the email record in Django admin |

---

## Troubleshooting

**"No active GmailAccount found"**
→ A Gmail account (OAuth or service account) must exist in the DB.
→ Run `uv run python manage.py check_gmail` to see what is connected.

**"Project id=X not found"**
→ Double-check the project ID in Django admin or the app.

**`is_indexed: False` after the pipeline**
→ Meilisearch is not running or the URL in settings is wrong.
→ Check: `uv run python manage.py check_meilisearch`

**`processing_status: failed`**
→ The AI agent crashed. Look at `ai_processing_result` in the admin page — it stores the full error.
→ Run with `--sync` and read the traceback in the terminal output.

**Pipeline task queued but nothing happens (`--wait` just times out)**
→ The Celery worker is not running.
→ Either start the worker, or switch to `--sync`.

**`sales_agent skipped=True`**
→ Expected — you didn't pass `--client-id`. Add `--client-id <id>` to test the Sales Order agent.

---

## Quick Reference Card

```bash
# Minimal smoke test
uv run python manage.py inject_test_email --sync

# Test with PDF
uv run python manage.py inject_test_email --with-pdf --sync

# Test full AI pipeline
uv run python manage.py inject_test_email --project-id 5 --client-id 3 --with-pdf --sync

# Test specific email content
uv run python manage.py inject_test_email \
    --sender client@company.com \
    --subject "Your subject here" \
    --body "Your email body here" \
    --project-id 5 --sync

# Test via real Celery (worker must be running)
uv run python manage.py inject_test_email --project-id 5 --with-pdf --wait
```
