"""
Celery tasks for integration app.
Handles periodic message fetching and other background tasks.
"""

import asyncio
import logging
from typing import Optional

from celery import shared_task
from django.utils import timezone

from integration.models.fireflies import FirefliesMeeting
from ai_agents.observability.celery_trace import trace_celery_llm_task

logger = logging.getLogger(__name__)


def fireflies_action_item_rule_key(meeting_id: int, title: str) -> str:
    """One open badge per meeting action item title (unique_open_badge_per_rule_object)."""
    from django.utils.text import slugify

    slug = slugify((title or "item")[:120]) or "item"
    return f"fireflies_action_item:{meeting_id}:{slug}"


def fireflies_clarification_rule_key(meeting_id: int, title: str) -> str:
    from django.utils.text import slugify

    slug = slugify((title or "clarification")[:120]) or "clarification"
    return f"fireflies_clarification:{meeting_id}:{slug}"


# ============================================================================
# Slack Tasks
# ============================================================================


@shared_task(name="integration.fetch_slack_messages")
def fetch_slack_messages_task():
    """
    Periodic Celery task to fetch messages from all active Slack channels.
    This task should be scheduled to run at regular intervals (e.g., every 5-30 minutes).

    Configure in settings.py CELERY_BEAT_SCHEDULE:

    'fetch-slack-messages': {
        'task': 'integration.fetch_slack_messages',
        'schedule': crontab(minute='*/15'),  # Every 15 minutes
    },
    """
    from integration.services import SlackMessageFetcherService

    logger.info("Starting Celery task: fetch_slack_messages")

    try:
        # Run async function in event loop
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

        total_messages = loop.run_until_complete(
            SlackMessageFetcherService.fetch_all_active_channels()
        )

        loop.close()

        logger.info(f"Celery task completed: fetched {total_messages} messages")
        return {
            "status": "success",
            "messages_fetched": total_messages,
        }

    except Exception as e:
        logger.error(f"Celery task failed: {e}", exc_info=True)
        return {
            "status": "error",
            "error": str(e),
        }


@shared_task(name="integration.fetch_channel_messages")
def fetch_channel_messages_task(channel_id: int):
    """
    Fetch messages for a specific channel.
    Can be triggered manually or scheduled for specific channels.

    Args:
        channel_id: Database ID of the SlackChannel to fetch messages from
    """
    from integration.models import SlackChannel
    from integration.services import SlackMessageFetcherService

    logger.info(
        f"Starting Celery task: fetch_channel_messages for channel_id={channel_id}"
    )

    try:
        channel = SlackChannel.objects.select_related("account").get(
            id=channel_id, is_active=True
        )

        # Run async function in event loop
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

        messages_count = loop.run_until_complete(
            SlackMessageFetcherService.fetch_and_store_channel_messages(
                channel=channel,
                account=channel.account,
            )
        )

        loop.close()

        logger.info(
            f"Celery task completed: fetched {messages_count} messages "
            f"from channel {channel.channel_name}"
        )
        return {
            "status": "success",
            "channel_id": channel_id,
            "channel_name": channel.channel_name,
            "messages_fetched": messages_count,
        }

    except SlackChannel.DoesNotExist as e:
        logger.error(f"Channel with id={channel_id} not found")
        return {
                    "status": "error",
                    "error": str(e),
                }


# ============================================================================
# Toast Daily Sales Summary Tasks
# ============================================================================


@shared_task(name="integration.process_toast_email")
def process_toast_email_task(email_id: int):
    """
    Process a Gmail email as a Toast Daily Sales Summary.

    Detects if the email is a Toast sales summary email and processes it
    to create client restock suggestions from structured spreadsheet reports,
    with DemandSignal records retained as the fallback for legacy inline CSVs.

    Args:
        email_id: Database ID of the GmailEmail to process
    """
    from integration.models import GmailEmail
    from integration.services import ToastEmailParser

    logger.info(f"Starting Celery task: process_toast_email for email_id={email_id}")

    try:
        email = GmailEmail.objects.select_related(
            "gmail_account",
            "client",
            "project",
        ).get(id=email_id, is_active=True)

        parser = ToastEmailParser()

        if not parser.can_parse(email):
            logger.info(f"Email {email_id} is not a Toast sales summary email. Skipping.")
            return {
                "status": "skipped",
                "reason": "not_toast_email",
            }

        result = parser.parse(email)

        logger.info(
            f"Toast email {email_id} processed: status={result.get('status')}, "
            f"demands_created={result.get('demands_created', 0)}"
        )

        return result

    except GmailEmail.DoesNotExist:
        logger.error(f"Email with id={email_id} not found")
        return {
            "status": "error",
            "error": f"Email with id={email_id} not found",
        }
    except Exception as e:
        logger.error(f"Toast email processing failed for {email_id}: {e}", exc_info=True)
        return {
            "status": "error",
            "error": str(e),
        }


@shared_task(name="integration.process_pending_toast_emails")
def process_pending_toast_emails_task():
    """
    Find Toast emails that need review and queue them for processing.

    Configure in CELERY_BEAT_SCHEDULE:
    'process-pending-toast-emails': {
        'task': 'integration.process_pending_toast_emails',
        'schedule': crontab(hour='*', minute=30),  # Every hour at :30
    },
    """
    from integration.models import ToastSalesEmail

    logger.info("Starting Celery task: process_pending_toast_emails")

    try:
        pending_emails = ToastSalesEmail.objects.filter(
            processing_status=ToastSalesEmail.ProcessingStatus.PENDING,
            requires_review=True,
        ).select_related("gmail_email")[:50]

        queued = 0
        for toast_record in pending_emails:
            process_toast_email_task.delay(toast_record.gmail_email_id)
            queued += 1

        logger.info(f"Queued {queued} Toast emails for review processing")

        return {
            "status": "success",
            "emails_queued": queued,
        }

    except Exception as e:
        logger.error(f"Pending Toast emails task failed: {e}", exc_info=True)
        return {
            "status": "error",
            "error": str(e),
        }
    except Exception as e:
        logger.error(f"Celery task failed: {e}", exc_info=True)
        return {
            "status": "error",
            "error": str(e),
        }


# ============================================================================
# Gmail Tasks
# ============================================================================


@shared_task(name="integration.fetch_gmail_messages")
def fetch_gmail_messages_task():
    """
    Periodic Celery task to fetch emails from all monitored senders.
    This task should be scheduled to run at regular intervals (e.g., every 10-30 minutes).

    Configure in settings.py CELERY_BEAT_SCHEDULE:

    'fetch-gmail-messages': {
        'task': 'integration.fetch_gmail_messages',
        'schedule': crontab(minute='*/10'),  # Every 10 minutes
    },
    """
    from integration.services import GmailMessageFetcherService

    logger.info("Starting Celery task: fetch_gmail_messages")

    try:
        # Run async function in event loop
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

        total_emails = loop.run_until_complete(
            GmailMessageFetcherService.fetch_all_monitored_senders()
        )

        loop.close()

        logger.info(f"Celery task completed: fetched {total_emails} emails")

        # Queue full pipeline for new unprocessed emails (attachments + Meilisearch + AI)
        from integration.models import GmailEmail

        new_emails = GmailEmail.objects.filter(
            is_processed_by_ai=False, is_indexed=False, is_active=True
        )

        pipeline_count = 0
        for email_obj in new_emails:
            process_new_email_pipeline_task.delay(email_obj.id)
            pipeline_count += 1

        logger.info(f"Queued {pipeline_count} emails for full pipeline processing")

        return {
            "status": "success",
            "emails_fetched": total_emails,
            "pipeline_queued": pipeline_count,
        }

    except Exception as e:
        logger.error(f"Celery task failed: {e}", exc_info=True)
        return {
            "status": "error",
            "error": str(e),
        }


@shared_task(name="integration.fetch_emails_for_sender_service_account")
def fetch_emails_for_sender_service_account_task(
    sender_email: str, max_results: int = 50
):
    """
    Fetch historical emails for a specific sender via service account credentials.
    Triggered when a new sender-project mapping is created using the service account.

    Args:
        sender_email: Sender email address to fetch from
        max_results: Maximum number of emails to fetch
    """
    from integration.models import ServiceAccountConfig
    from integration.services import GmailMessageFetcherService

    logger.info(
        f"Starting Celery task: fetch_emails_for_sender_service_account "
        f"for sender={sender_email}"
    )

    try:
        config = ServiceAccountConfig.objects.get(is_active=True)

        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

        emails_count = loop.run_until_complete(
            GmailMessageFetcherService.fetch_and_store_emails_for_sender_service_account(
                config,
                sender_email,
                max_results=max_results,
            )
        )

        loop.close()

        logger.info(
            f"Service account sender fetch completed: {emails_count} emails "
            f"from {sender_email}"
        )

        # Queue full pipeline for newly stored emails
        from integration.models import GmailEmail

        new_emails = GmailEmail.objects.filter(
            sender_email__iexact=sender_email,
            is_processed_by_ai=False,
            is_indexed=False,
            is_active=True,
        )

        pipeline_count = 0
        for email_obj in new_emails:
            process_new_email_pipeline_task.delay(email_obj.id)
            pipeline_count += 1

        return {
            "status": "success",
            "sender_email": sender_email,
            "emails_fetched": emails_count,
            "pipeline_queued": pipeline_count,
        }

    except ServiceAccountConfig.DoesNotExist:
        logger.error("No active ServiceAccountConfig found for sender backfill")
        return {
            "status": "error",
            "error": "No active service account configured",
        }
    except Exception as e:
        logger.error(
            f"Service account sender fetch failed for {sender_email}: {e}",
            exc_info=True,
        )
        return {
            "status": "error",
            "error": str(e),
        }


@shared_task(name="integration.fetch_emails_for_sender")
def fetch_emails_for_sender_task(
    gmail_account_id: int, sender_email: str, max_results: int = 50
):
    """
    Fetch emails for a specific sender via OAuth.
    Triggered when a new sender-project mapping is created.

    Args:
        gmail_account_id: Database ID of the GmailAccount (OAuth)
        sender_email: Sender email address to fetch from
        max_results: Maximum number of emails to fetch
    """
    from integration.models import GmailAccount
    from integration.services import GmailMessageFetcherService

    logger.info(
        f"Starting Celery task: fetch_emails_for_sender for account={gmail_account_id}, sender={sender_email}"
    )

    try:
        gmail_account = GmailAccount.objects.get(id=gmail_account_id, is_active=True)

        # Run async function in event loop
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

        emails_count = loop.run_until_complete(
            GmailMessageFetcherService.fetch_and_store_emails_for_sender(
                gmail_account,
                sender_email,
                max_results=max_results,
            )
        )

        loop.close()

        logger.info(
            f"Celery task completed: fetched {emails_count} emails "
            f"from sender {sender_email}"
        )

        # Queue full pipeline for new unprocessed emails
        from integration.models import GmailEmail

        new_emails = GmailEmail.objects.filter(
            sender_email__iexact=sender_email,
            is_processed_by_ai=False,
            is_indexed=False,
            is_active=True,
        )

        pipeline_count = 0
        for email_obj in new_emails:
            process_new_email_pipeline_task.delay(email_obj.id)
            pipeline_count += 1

        return {
            "status": "success",
            "gmail_account_id": gmail_account_id,
            "sender_email": sender_email,
            "emails_fetched": emails_count,
            "pipeline_queued": pipeline_count,
        }

    except GmailAccount.DoesNotExist:
        logger.error(f"GmailAccount with id={gmail_account_id} not found")
        return {
            "status": "error",
            "error": f"GmailAccount with id={gmail_account_id} not found",
        }
    except Exception as e:
        logger.error(f"Celery task failed: {e}", exc_info=True)
        return {
            "status": "error",
            "error": str(e),
        }


@shared_task(name="integration.process_email_with_ai")
@trace_celery_llm_task("celery_process_email_ai", "email_pipeline")
def process_email_with_ai_task(email_id: int):
    """
    Process a Gmail email with AI:
    1. Digest — classify, summarize, extract action items (gpt-4o-mini)
    2. Gate — skip non-actionable emails
    3. Create ActionItemBadges from extracted action items
    4. Sales order agent — create orders (if actionable + client linked)
    """
    from ai_agents.agents.gmail_sales_order_agent import run_gmail_sales_order_agent
    from integration.models import GmailEmail, ProcessingStatus
    from integration.services.email_digest import EmailDigestService

    logger.info(f"Starting process_email_with_ai for email_id={email_id}")

    try:
        email = GmailEmail.objects.select_related(
            "gmail_account", "client", "project",
        ).get(id=email_id, is_active=True)

        project = email.project
        if not project:
            logger.warning(f"Email {email_id} not linked to project. Skipping.")
            return {"status": "skipped", "reason": "Email not linked to project"}

        client = email.client or getattr(project, "client", None)

        email.processing_status = ProcessingStatus.PROCESSING
        email.save(update_fields=["processing_status"])

        # ----- Build existing tasks list for digest context -----
        from project.models import Task
        existing_tasks_qs = Task.objects.filter(project=project).order_by("-created_at")
        existing_tasks_simple = [
            {"id": t.id, "name": t.name, "status": t.status}
            for t in existing_tasks_qs
        ]

        # =====================================================================
        # STEP 1: AI Digest — classify + summarize + extract action items
        # =====================================================================
        digest = EmailDigestService.digest(
            subject=email.subject or "",
            body=email.body_text or email.body_html or "",
            sender=email.sender_name or email.sender_email or "",
            project_name=project.name,
            project_type=getattr(project, "work_type_category", "") or "",
            existing_tasks=existing_tasks_simple,
        )

        email.ai_summary = digest.ai_summary
        email.action_type = digest.action_type
        email.save(update_fields=["ai_summary", "action_type"])

        logger.info(
            f"Email {email_id} digest: action_type={digest.action_type}, "
            f"action_items={len(digest.action_items)}, "
            f"related_tasks={digest.related_task_ids}"
        )

        # =====================================================================
        # STEP 2: Gate — skip for non-actionable emails
        # =====================================================================
        if digest.action_type in ("informational", "no_action"):
            email.processing_status = ProcessingStatus.COMPLETED
            email.is_processed_by_ai = True
            email.task_processed = True
            email.processed_at = timezone.now()
            email.ai_processing_result = {
                "digest": {
                    "ai_summary": digest.ai_summary,
                    "action_type": digest.action_type,
                    "related_task_ids": digest.related_task_ids,
                    "action_items_count": 0,
                },
                "badges": {"skipped": True, "reason": digest.action_type},
                "sales_order_agent": {"skipped": True, "reason": digest.action_type},
            }
            email.save(update_fields=[
                "processing_status", "is_processed_by_ai",
                "task_processed", "processed_at", "ai_processing_result",
            ])
            logger.info(f"Email {email_id} classified as {digest.action_type} — agents skipped.")
            return {
                "status": "success",
                "email_id": email_id,
                "action_type": digest.action_type,
                "agents_skipped": True,
            }

        # =====================================================================
        # STEP 3: Create ActionItemBadges from extracted action items
        # =====================================================================
        badge_result = _create_email_action_badges(email, digest)

        # =====================================================================
        # STEP 4: Sales order agent (if client linked)
        # =====================================================================
        sales_order_result = {"success": False, "skipped": True, "reason": "No client linked"}
        if client:
            email_data = {
                "user": email.sender_name or email.sender_email,
                "email": email.sender_email,
                "subject": email.subject,
                "body": email.body_text or email.body_html or "",
                "received_at": email.received_at.isoformat() if email.received_at else None,
                "ai_summary": digest.ai_summary,
            }
            logger.info(f"Running GmailSalesOrderAgent for email {email_id}...")
            sales_order_result = run_gmail_sales_order_agent(
                email=email_data,
                client_id=client.id,
                project_id=project.id,
                project_name=project.name,
                email_id=email.id,
            )

        # =====================================================================
        # STEP 5: Finalize
        # =====================================================================
        combined_result = {
            "digest": {
                "ai_summary": digest.ai_summary,
                "action_type": digest.action_type,
                "related_task_ids": digest.related_task_ids,
                "action_items_count": len(digest.action_items),
            },
            "badges": badge_result,
            "sales_order_agent": sales_order_result,
        }
        email.processing_status = ProcessingStatus.COMPLETED
        email.is_processed_by_ai = True
        email.task_processed = True
        email.processed_at = timezone.now()
        email.ai_processing_result = combined_result
        email.save(update_fields=[
            "processing_status", "is_processed_by_ai",
            "task_processed", "processed_at", "ai_processing_result",
        ])

        logger.info(
            f"AI processing completed for email {email_id}: "
            f"action_type={digest.action_type}, "
            f"badges={badge_result}"
        )

        return {
            "status": "success",
            "email_id": email_id,
            "project_id": project.id,
            "action_type": digest.action_type,
            "badges_created": badge_result["action_badges_created"],
            "clarifications_created": badge_result["clarification_badges_created"],
            "sales_order_agent_success": sales_order_result.get("success", False),
        }

    except GmailEmail.DoesNotExist:
        logger.error(f"Email with id={email_id} not found")
        return {"status": "error", "error": f"Email with id={email_id} not found"}
    except Exception as e:
        logger.error(f"AI processing failed for email {email_id}: {e}", exc_info=True)
        try:
            email = GmailEmail.objects.get(id=email_id)
            email.processing_status = ProcessingStatus.FAILED
            email.ai_processing_result = {
                "error": str(e),
                "error_type": type(e).__name__,
            }
            email.save(update_fields=["processing_status", "ai_processing_result"])
        except Exception as save_err:
            logger.error("Failed to mark email %d as failed: %s", email_id, save_err)
        return {"status": "error", "error": str(e)}


def _build_formatted_tasks(tasks_qs):
    """Format task queryset for the task agent prompt."""
    formatted = []
    for task in tasks_qs:
        task_data = {
            "id": task.id,
            "name": task.name,
            "description": task.description,
            "status": task.status,
            "priority": task.priority,
            "is_ai_generated": task.is_ai_generated,
            "depends_on_task_id": task.depends_on.id if task.depends_on else None,
            "dependent_status": task.dependent_status if task.depends_on else None,
        }
        if task.depends_on:
            task_data["depends_on_task"] = {
                "id": task.depends_on.id,
                "name": task.depends_on.name,
                "status": task.depends_on.status,
            }
        if task.parent:
            task_data["parent_task"] = {
                "id": task.parent.id,
                "name": task.parent.name,
                "status": task.parent.status,
            }
        formatted.append(task_data)
    return formatted


def _post_process_agent_results(*, email, digest, task_agent_result):
    """Create TaskComments and populate tracking FKs after agents run."""
    from project.models import Task, TaskComment

    metrics = task_agent_result.get("metrics", {})
    created_ids = metrics.get("tasks_created_ids", [])
    updated_ids = metrics.get("tasks_updated_ids", [])

    subject = email.subject or "(no subject)"
    summary = digest.ai_summary or ""
    comment_body_create = f"\U0001f4e7 Created from email: {subject}\n\n{summary}"
    comment_body_update = f"\U0001f4e7 Email update: {subject}\n\n{summary}"

    for task_id in created_ids:
        try:
            task = Task.objects.get(id=task_id)
            TaskComment.objects.create(task=task, comment=comment_body_create)
        except Task.DoesNotExist:
            logger.warning(f"Task {task_id} from agent result not found, skipping comment")

    for task_id in updated_ids:
        try:
            task = Task.objects.get(id=task_id)
            TaskComment.objects.create(task=task, comment=comment_body_update)
        except Task.DoesNotExist:
            logger.warning(f"Task {task_id} from agent result not found, skipping comment")

    if created_ids:
        try:
            email.task_created = Task.objects.get(id=created_ids[0])
        except Task.DoesNotExist:
            pass

    if updated_ids:
        try:
            email.task_comment_added_to = Task.objects.get(id=updated_ids[0])
        except Task.DoesNotExist:
            pass


def _create_email_action_badges(email, digest):
    """
    Create ActionItemBadges from email digest action items.
    Mirrors Fireflies badge creation pattern with confidence thresholds
    adjusted by the learning loop.
    """
    from ai_agents.models import ActionItemBadge
    from django.contrib.contenttypes.models import ContentType
    from django.utils import timezone as tz
    from datetime import timedelta
    from integration.services.learning import RoutingLearningService

    action_items = digest.action_items
    if not action_items:
        return {"action_badges_created": 0, "clarification_badges_created": 0, "items_dropped": 0}

    owner = _resolve_badge_owner(email)
    if not owner:
        logger.warning("No badge owner for email %s, skipping badge creation", email.id)
        return {"action_badges_created": 0, "clarification_badges_created": 0, "items_dropped": 0}

    email_ct = ContentType.objects.get_for_model(email)
    expires_default = tz.now() + timedelta(days=5)

    sender = (email.sender_email or "").lower()
    sender_domain = sender.split("@")[-1] if "@" in sender else ""
    action_threshold = RoutingLearningService.get_confidence_threshold(sender_domain)
    drop_threshold = action_threshold - 0.2

    action_count = 0
    clarification_count = 0
    dropped_count = 0

    for item in action_items:
        confidence = float(item.get("confidence", 0.8))

        if confidence < drop_threshold:
            dropped_count += 1
            continue

        if confidence >= action_threshold:
            ActionItemBadge.objects.create(
                badge_type="warning",
                description=item.get("description", ""),
                rule_key="email_action_item",
                content_type=email_ct,
                object_id=email.pk,
                owner=owner,
                source="email",
                source_email=email,
                title=item.get("title", "Untitled Action Item")[:255],
                suggested_assignee=item.get("suggested_assignee_email") or "",
                priority=item.get("priority", "medium") if item.get("priority") in ("high", "medium", "low") else "medium",
                confidence=confidence,
                action_status="pending",
                expires_at=expires_default,
            )
            action_count += 1
        else:
            ActionItemBadge.objects.create(
                badge_type="bravo",
                description=item.get("description", ""),
                rule_key="email_clarification",
                content_type=email_ct,
                object_id=email.pk,
                owner=owner,
                source="bravo",
                source_email=email,
                title=f"Bravo needs help: {item.get('title', '')[:120]}",
                suggested_assignee=item.get("suggested_assignee_email") or "",
                confidence=confidence,
                action_status="pending",
                expires_at=expires_default,
            )
            clarification_count += 1

    logger.info(
        "Email %s badge creation: %d action, %d clarification, %d dropped (threshold=%.2f)",
        email.id, action_count, clarification_count, dropped_count, action_threshold,
    )

    return {
        "action_badges_created": action_count,
        "clarification_badges_created": clarification_count,
        "items_dropped": dropped_count,
    }


def _resolve_badge_owner(email):
    """Resolve badge owner: first project assignee → email account owner."""
    project = email.project
    if project:
        first_assignee = project.assignees.first()
        if first_assignee:
            return first_assignee
    if email.gmail_account and email.gmail_account.user:
        return email.gmail_account.user
    return None


@shared_task(name="integration.process_gmail_pubsub_notification")
def process_gmail_pubsub_notification_task(gmail_account_id: int, new_history_id: str):
    """
    Process Gmail Pub/Sub notification.
    Triggered by webhook when Gmail sends push notification about new email.

    Args:
        gmail_account_id: Database ID of the GmailAccount that received notification
        new_history_id: New history ID from Pub/Sub notification
    """
    from integration.models import GmailAccount
    from integration.services import GmailMessageFetcherService

    logger.info(
        f"Starting Celery task: process_gmail_pubsub_notification "
        f"for account_id={gmail_account_id}, history_id={new_history_id}"
    )

    try:
        gmail_account = GmailAccount.objects.get(id=gmail_account_id, is_active=True)

        # Run async function in event loop
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

        result = loop.run_until_complete(
            GmailMessageFetcherService.process_pubsub_notification(
                gmail_account, new_history_id
            )
        )

        loop.close()

        # Queue full pipeline for ALL stored emails (attachments + Meilisearch + AI)
        # The pipeline task itself decides whether to queue AI processing (only for project-linked)
        for email_id in result.get("all_stored_email_ids", []):
            process_new_email_pipeline_task.delay(email_id)
            logger.info(f"Queued full pipeline for email {email_id}")

        logger.info(
            f"Pub/Sub notification processed: {result['new_messages']} new messages, "
            f"{result['matched_senders']} matched monitored senders"
        )

        return {
            "status": "success",
            "gmail_account": gmail_account.email_address,
            "new_messages": result["new_messages"],
            "matched_senders": result["matched_senders"],
            "emails_stored": result["emails_stored"],
            "ai_processing_queued": len(result["emails_queued_for_ai"]),
        }

    except GmailAccount.DoesNotExist:
        logger.error(f"Gmail account with id={gmail_account_id} not found")
        return {
            "status": "error",
            "error": f"Gmail account with id={gmail_account_id} not found",
        }
    except Exception as e:
        logger.error(f"Pub/Sub notification processing failed: {e}", exc_info=True)
        return {
            "status": "error",
            "error": str(e),
        }


# ============================================================================
# Billing Email Processing Tasks
# ============================================================================


@shared_task(name="integration.process_billing_for_email")
def process_billing_for_email_task(email_id: int):
    """
    Process billing for a single GmailEmail with PDF attachments.
    Creates a BillingEmail tracking record and generates Bills.

    Args:
        email_id: Database ID of the GmailEmail to process
    """
    from billing.services.billing_email_processor import BillingEmailProcessorService
    from integration.models import GmailEmail

    logger.info(
        f"Starting Celery task: process_billing_for_email for email_id={email_id}"
    )

    try:
        email = GmailEmail.objects.get(id=email_id, is_active=True)

        # Skip if already has a completed/processing billing record
        if hasattr(
            email, "billing_record"
        ) and email.billing_record.processing_status in ("completed", "processing"):
            logger.info(
                f"Email {email_id} already has billing record with status={email.billing_record.processing_status}. Skipping."
            )
            return {"status": "skipped", "reason": "already_processed"}

        result = BillingEmailProcessorService().process_email(email)

        logger.info(
            f"Billing processing completed for email {email_id}: {result.get('status')}"
        )
        return result

    except GmailEmail.DoesNotExist:
        logger.error(f"Email with id={email_id} not found")
        return {"status": "error", "error": f"Email with id={email_id} not found"}
    except Exception as e:
        logger.error(
            f"Billing processing failed for email {email_id}: {e}", exc_info=True
        )
        return {"status": "error", "error": str(e)}


@shared_task(name="integration.process_pending_billing_emails")
def process_pending_billing_emails_task():
    """
    Hourly catch-up: find GmailEmails with PDFs that have no billing record
    or a pending billing record, and queue them for processing.

    Configure in settings.py CELERY_BEAT_SCHEDULE:

    'process-billing-emails': {
        'task': 'integration.process_pending_billing_emails',
        'schedule': crontab(minute=0),  # Every hour at :00
    },
    """
    from django.db.models import Q

    from integration.models import GmailEmail

    logger.info("Starting Celery task: process_pending_billing_emails")

    try:
        unprocessed = (
            GmailEmail.objects.filter(
                attachments_count__gt=0,
                is_active=True,
            )
            .filter(
                Q(billing_record__isnull=True)
                | Q(billing_record__processing_status="pending")
            )
            .values_list("id", flat=True)[:100]
        )

        queued = 0
        for eid in unprocessed:
            process_billing_for_email_task.delay(eid)
            queued += 1

        logger.info(f"Queued {queued} emails for billing processing")

        return {
            "status": "success",
            "emails_queued": queued,
        }

    except Exception as e:
        logger.error(f"Pending billing emails task failed: {e}", exc_info=True)
        return {
            "status": "error",
            "error": str(e),
        }


# ============================================================================
# PO Tracking Task
# ============================================================================


@shared_task(name="integration.process_po_tracking_from_email")
@trace_celery_llm_task("celery_po_tracking", "po_tracking")
def process_po_tracking_from_email_task(email_id: int):
    """
    Check if an incoming email is from a vendor and contains a PO status update.
    If so, extract the PO code and status from the email body/attachments,
    match it to a vendor's Purchase Order, and auto-update the status.

    Args:
        email_id: Database ID of the GmailEmail to process
    """
    from integration.models import GmailEmail
    from purchase_order.services.po_tracking import POTrackingService

    logger.info(f"Starting PO tracking check for email_id={email_id}")

    try:
        email = GmailEmail.objects.get(id=email_id, is_active=True)
    except GmailEmail.DoesNotExist:
        logger.error(f"Email with id={email_id} not found for PO tracking")
        return {"status": "error", "error": f"Email with id={email_id} not found"}

    try:
        result = POTrackingService().process_email(email)
        logger.info(f"PO tracking result for email {email_id}: {result.get('status')}")
        return result
    except Exception as e:
        logger.error(f"PO tracking failed for email {email_id}: {e}", exc_info=True)
        return {"status": "error", "error": str(e)}


@shared_task(name="integration.process_new_email_pipeline")
def process_new_email_pipeline_task(email_id: int):
    """
    Full processing pipeline for a new email:
    1. Download attachments → save as Assets → index in Meilisearch (library_assets via signal)
    2. Index email content in Meilisearch (email_messages)
    3. Run existing AI processing if project-linked
    """
    from integration.models import GmailEmail
    from integration.search import add_or_update_email_document
    from integration.search.types import EmailDocument
    from integration.services import GmailAttachmentService

    logger.info(f"Starting email pipeline for email_id={email_id}")

    try:
        email = GmailEmail.objects.select_related(
            "gmail_account",
            "client",
            "project",
            "email_thread",
        ).get(id=email_id, is_active=True)

        # Step 1: Download attachments and save as Assets
        if email.attachments_count > 0:
            try:
                email_context = {
                    "email_id": email.id,
                    "subject": email.subject or "",
                    "sender_email": email.sender_email or "",
                    "client_id": email.client_id,
                    "project_id": email.project_id,
                }
                saved_attachments = asyncio.run(
                    GmailAttachmentService.download_and_save_all_attachments(
                        email.gmail_account,
                        email.message_id,
                        email_context=email_context,
                    )
                )

                email.attachments_metadata = saved_attachments
                email.save(update_fields=["attachments_metadata"])
                logger.info(
                    f"Saved {len(saved_attachments)} attachments for email {email_id}"
                )
            except Exception as e:
                logger.error(
                    f"Attachment download failed for email {email_id}: {e}",
                    exc_info=True,
                )

        # Step 2: Index email content in Meilisearch
        try:
            # Build attachment metadata from saved attachments
            attachments_metadata = email.attachments_metadata or []
            attachment_names = " ".join(
                a.get("filename", "") for a in attachments_metadata if a.get("filename")
            )
            attachment_types = [
                a.get("mime_type", "")
                for a in attachments_metadata
                if a.get("mime_type")
            ]
            attachment_asset_ids = [
                a["asset_id"] for a in attachments_metadata if a.get("asset_id")
            ]

            doc = EmailDocument(
                id=email.id,
                message_id=email.message_id,
                thread_id=email.thread_id,
                subject=email.subject or "",
                body_text=email.body_text or "",
                sender_email=email.sender_email,
                sender_name=email.sender_name or "",
                client_id=email.client_id,
                client_name=email.client.name if email.client else "",
                project_id=email.project_id,
                project_name=email.project.name if email.project else "",
                received_at=email.received_at,
                has_attachments=email.attachments_count > 0,
                attachments_count=email.attachments_count,
                attachment_names=attachment_names,
                attachment_types=attachment_types,
                attachment_asset_ids=attachment_asset_ids,
                is_processed_by_ai=email.is_processed_by_ai,
            )
            add_or_update_email_document(doc)
            email.is_indexed = True
            email.save(update_fields=["is_indexed"])
            logger.info(f"Indexed email {email_id} in Meilisearch")
        except Exception as e:
            logger.error(
                f"Meilisearch indexing failed for email {email_id}: {e}", exc_info=True
            )

        # Todo: temporary close it after complete billing need to fix this part
        # # Step 3: Queue billing processing if email has PDF attachments
        # # (runs after attachments are saved so metadata is available)
        # if email.attachments_count > 0:
        #     meta = email.attachments_metadata or []
        #     has_pdf = any(
        #         a.get("mime_type") == "application/pdf"
        #         or a.get("filename", "").lower().endswith(".pdf")
        #         for a in meta
        #         if a.get("asset_id")
        #     )
#         if has_pdf:
        #         process_billing_for_email_task.delay(email_id)
        #         logger.info(
        #             f"Queued billing processing for email {email_id} (has PDFs)"
        #         )

        # Step 3.5: Check if this is a Toast sales summary email
        from integration.services.toast_email_parser import ToastEmailParser

        toast_result = None
        parser = ToastEmailParser()
        if parser.can_parse(email):
            logger.info(f"Detected Toast sales summary for email {email_id}")
            toast_result = parser.parse(email)
            logger.info(
                f"Toast email {email_id} processed: status={toast_result.get('status')}, "
                f"demands_created={toast_result.get('demands_created', 0)}, "
                f"requires_review={toast_result.get('requires_review', False)}"
            )
            if toast_result.get("status") == "success" and not toast_result.get("requires_review"):
                return {
                    "status": "success",
                    "email_id": email_id,
                    "toast_processed": True,
                    "demands_created": toast_result.get("demands_created", 0),
                }

        # Step 4: Enhanced routing
        from integration.services.email_router import EmailRoutingService

        routing_result = EmailRoutingService.route_email(email)
        email.refresh_from_db()

        if routing_result.skipped:
            return {
                "status": "success",
                "email_id": email_id,
                "attachments_saved": len(email.attachments_metadata or []),
                "indexed": email.is_indexed,
                "routing": "skipped",
                "skip_reason": routing_result.skip_reason,
            }

        # Step 5: Queue AI processing if routed to a project
        ai_queued = False
        if email.routing_status == "auto_routed" and email.project_id:
            process_email_with_ai_task.delay(email_id)
            logger.info(f"Queued AI processing for routed email {email_id}")
            ai_queued = True

        # Step 5.5: Queue PO tracking check for vendor status updates
        po_tracking_queued = False
        try:
            process_po_tracking_from_email_task.delay(email_id)
            po_tracking_queued = True
        except Exception:
            logger.warning(f"Failed to queue PO tracking for email {email_id}", exc_info=True)

        return {
            "status": "success",
            "email_id": email_id,
            "attachments_saved": len(email.attachments_metadata or []),
            "indexed": email.is_indexed,
            "ai_queued": ai_queued,
            "po_tracking_queued": po_tracking_queued,
            "routing_status": email.routing_status,
            "routing_strategy": email.routing_strategy,
            "toast_processed": toast_result is not None and toast_result.get("status") == "success",
            "toast_demands_created": toast_result.get("demands_created", 0) if toast_result else 0,
        }

    except GmailEmail.DoesNotExist:
        logger.error(f"Email {email_id} not found for pipeline")
        return {"status": "error", "error": f"Email {email_id} not found"}
    except Exception as e:
        logger.error(f"Email pipeline failed for {email_id}: {e}", exc_info=True)
        return {"status": "error", "error": str(e)}


@shared_task(name="integration.process_service_account_pubsub")
def process_service_account_pubsub_task(config_id: int, new_history_id: str):
    """
    Process Gmail Pub/Sub notification for service account mode.

    Args:
        config_id: ServiceAccountConfig ID
        new_history_id: New history ID from Pub/Sub notification
    """
    from integration.models import ServiceAccountConfig
    from integration.services import GmailMessageFetcherService

    logger.info(f"Processing service account pubsub for config_id={config_id}")

    try:
        config = ServiceAccountConfig.objects.get(id=config_id, is_active=True)

        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        result = loop.run_until_complete(
            GmailMessageFetcherService.process_service_account_notification(
                config, new_history_id
            )
        )
        loop.close()

        # Queue full pipeline for ALL stored emails (attachments + Meilisearch + AI)
        # The pipeline task itself decides whether to queue AI processing (only for project-linked)
        for email_id in result.get("all_stored_email_ids", []):
            process_new_email_pipeline_task.delay(email_id)

        logger.info(
            f"Service account pubsub processed: "
            f"new={result['new_messages']}, stored={result['emails_stored']}"
        )

        return {
            "status": "success",
            **result,
        }

    except ServiceAccountConfig.DoesNotExist:
        logger.error(f"ServiceAccountConfig {config_id} not found")
        return {"status": "error", "error": f"Config {config_id} not found"}
    except Exception as e:
        logger.error(f"Service account pubsub failed: {e}", exc_info=True)
        return {"status": "error", "error": str(e)}


@shared_task(name="integration.retry_failed_attachments")
def retry_failed_attachments_task(email_id: int):
    """
    Retry downloading and saving attachments for a single email where saving
    previously failed (asset_id missing from attachments_metadata).

    Skips attachments that already have a valid asset_id.
    Updates attachments_metadata and re-indexes in Meilisearch on success.
    """
    from integration.models import GmailEmail
    from integration.search import add_or_update_email_document
    from integration.search.types import EmailDocument
    from integration.services import GmailAttachmentService

    logger.info(f"Retrying attachments for email_id={email_id}")

    try:
        email = GmailEmail.objects.select_related(
            "gmail_account", "client", "project"
        ).get(id=email_id, is_active=True)
    except GmailEmail.DoesNotExist:
        logger.error(f"Email {email_id} not found for attachment retry")
        return {"status": "error", "error": "Email not found"}

    existing_meta = email.attachments_metadata or []

    # Build set of attachment_ids already saved successfully
    already_saved = {a["attachment_id"] for a in existing_meta if a.get("asset_id")}

    # Find which attachments still need saving
    needs_retry = [a for a in existing_meta if not a.get("asset_id")]

    if not needs_retry and existing_meta:
        logger.info(f"Email {email_id}: all attachments already saved, skipping")
        return {"status": "skipped", "reason": "all attachments already saved"}

    try:
        email_context = {
            "email_id": email.id,
            "subject": email.subject or "",
            "sender_email": email.sender_email or "",
            "client_id": email.client_id,
            "project_id": email.project_id,
        }

        download_kwargs = {"email_context": email_context}
        if needs_retry:
            download_kwargs["attachments"] = needs_retry
        saved = asyncio.run(
            GmailAttachmentService.download_and_save_all_attachments(
                email.gmail_account,
                email.message_id,
                **download_kwargs,
            )
        )

        # Merge: keep already-saved entries, replace failed ones with new results
        already_saved_entries = [a for a in existing_meta if a.get("asset_id")]
        merged = already_saved_entries + saved
        email.attachments_metadata = merged
        email.save(update_fields=["attachments_metadata"])

        newly_saved = [a for a in saved if a.get("asset_id")]
        logger.info(
            f"Email {email_id}: saved {len(newly_saved)}/{len(needs_retry or saved)} attachments"
        )

        # Re-index in Meilisearch with updated attachment data
        try:
            attachment_names = " ".join(
                a.get("filename", "") for a in merged if a.get("filename")
            )
            attachment_types = [
                a.get("mime_type", "") for a in merged if a.get("mime_type")
            ]
            attachment_asset_ids = [a["asset_id"] for a in merged if a.get("asset_id")]

            doc = EmailDocument(
                id=email.id,
                message_id=email.message_id,
                thread_id=email.thread_id,
                subject=email.subject or "",
                body_text=email.body_text or "",
                sender_email=email.sender_email,
                sender_name=email.sender_name or "",
                client_id=email.client_id,
                client_name=email.client.name if email.client else "",
                project_id=email.project_id,
                project_name=email.project.name if email.project else "",
                received_at=email.received_at,
                has_attachments=email.attachments_count > 0,
                attachments_count=email.attachments_count,
                attachment_names=attachment_names,
                attachment_types=attachment_types,
                attachment_asset_ids=attachment_asset_ids,
                is_processed_by_ai=email.is_processed_by_ai,
            )
            add_or_update_email_document(doc)
            email.is_indexed = True
            email.save(update_fields=["is_indexed"])
        except Exception as idx_err:
            logger.warning(f"Email {email_id}: Meilisearch re-index failed: {idx_err}")

        return {
            "status": "success",
            "email_id": email_id,
            "newly_saved": len(newly_saved),
            "total_attachments": len(merged),
        }

    except Exception as e:
        logger.error(
            f"Attachment retry failed for email {email_id}: {e}", exc_info=True
        )
        return {"status": "error", "error": str(e)}


@shared_task(name="integration.retry_all_failed_attachments")
def retry_all_failed_attachments_task(limit: int = 200):
    """
    Find all emails with missing attachment assets and queue retry tasks.
    Safe to run multiple times — skips emails where all attachments are already saved.

    Configure in CELERY_BEAT_SCHEDULE for periodic catch-up:
    'retry-failed-attachments': {
        'task': 'integration.retry_all_failed_attachments',
        'schedule': crontab(hour=3, minute=0),  # Daily at 3 AM
    }
    """
    from integration.models import GmailEmail

    # Find emails that have attachments but at least one is missing asset_id
    candidates = GmailEmail.objects.filter(
        attachments_count__gt=0,
        is_active=True,
    ).only("id", "attachments_metadata")[: limit * 2]  # over-fetch to filter in Python

    queued = 0
    skipped = 0
    for email in candidates:
        meta = email.attachments_metadata or []
        needs_retry = not meta or any(a for a in meta if not a.get("asset_id"))
        if needs_retry:
            retry_failed_attachments_task.delay(email.id)
            queued += 1
        else:
            skipped += 1
        if queued >= limit:
            break

    logger.info(f"retry_all_failed_attachments: queued={queued}, already_ok={skipped}")
    return {"status": "success", "queued": queued, "already_ok": skipped}


@shared_task(name="integration.renew_gmail_watches")
def renew_gmail_watches_task():
    """
    Renew expiring Gmail watches.
    Should be scheduled to run daily (watches expire after 7 days).

    Configure in settings.py CELERY_BEAT_SCHEDULE:

    'renew-gmail-watches': {
        'task': 'integration.renew_gmail_watches',
        'schedule': crontab(hour=2, minute=0),  # Daily at 2 AM
    },
    """
    from integration.services import GmailWatchService

    logger.info("Starting Celery task: renew_gmail_watches")

    try:
        # Run async function in event loop
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

        # Renew watches expiring within next 24 hours
        result = loop.run_until_complete(
            GmailWatchService.renew_all_expiring_watches(hours=24)
        )

        loop.close()

        logger.info(
            f"Watch renewal completed: {result['renewed']} renewed "
            f"(OAuth: {result.get('oauth_renewed', 0)}, "
            f"SA: {result.get('service_account_renewed', 0)}), "
            f"{result['failed']} failed"
        )

        return {
            "status": "success",
            "total": result["total"],
            "renewed": result["renewed"],
            "oauth_renewed": result.get("oauth_renewed", 0),
            "service_account_renewed": result.get("service_account_renewed", 0),
            "failed": result["failed"],
            "errors": result["errors"],
        }

    except Exception as e:
        logger.error(f"Watch renewal task failed: {e}", exc_info=True)
        return {
            "status": "error",
            "error": str(e),
        }


# ============================================================================
# ORDER INTAKE TASKS
# ============================================================================


@shared_task(name="integration.process_order_intake")
@trace_celery_llm_task("celery_order_intake", "order_intake")
def process_order_intake_task(fireflies_meeting_id: int):
    """
    Process Fireflies meeting transcript for order intake.
    This task analyzes the transcript and creates clients, projects, and orders.

    Args:
        fireflies_meeting_id: Database ID of the FirefliesMeeting to process
    """
    from ai_agents.agents.order_intake_agent import OrderIntakeAgent
    from integration.models import FirefliesMeeting

    logger.info(
        f"Starting Celery task: process_order_intake for meeting_id={fireflies_meeting_id}"
    )

    try:
        meeting = FirefliesMeeting.objects.get(id=fireflies_meeting_id)

        if not meeting.transcript_text:
            logger.warning(f"Meeting {fireflies_meeting_id} has no transcript text")
            return {
                "status": "skipped",
                "message": "No transcript text available",
            }

        # Initialize AI agent
        agent = OrderIntakeAgent()

        # Process the transcript
        result = agent.process_meeting_transcript(
            meeting_title=meeting.title or "Untitled Meeting",
            organizer_email=meeting.organizer_email,
            transcript_text=meeting.transcript_text,
            participants=meeting.participants or [],
            meeting_date=meeting.meeting_date.isoformat()
            if meeting.meeting_date
            else None,
        )

        logger.info(
            f"Order intake processing completed for meeting {fireflies_meeting_id}: "
            f"status={result.get('status')}"
        )

        return result

    except FirefliesMeeting.DoesNotExist:
        logger.error(f"FirefliesMeeting {fireflies_meeting_id} not found")
        return {
            "status": "error",
            "error": "Meeting not found",
        }
    except Exception as e:
        logger.error(f"Failed to process order intake: {e}", exc_info=True)
        return {
            "status": "error",
            "error": str(e),
        }


# ============================================================================
# Fireflies Tasks
# ============================================================================


@shared_task(name="integration.index_fireflies_participants")
def index_fireflies_participants_task(meeting_id: int):
    """
    Index meeting participants against Scout entities for proactive suggestions.
    """
    from integration.services.fireflies_participant_index import (
        FirefliesParticipantIndexService,
    )

    logger.info(
        "Starting Celery task: index_fireflies_participants for meeting_id=%s",
        meeting_id,
    )
    try:
        indexed = FirefliesParticipantIndexService.index_meeting(meeting_id)
        return {"status": "success", "indexed": indexed}
    except Exception as e:
        logger.error(
            "Failed to index Fireflies participants for meeting %s: %s",
            meeting_id,
            e,
            exc_info=True,
        )
        return {"status": "error", "error": str(e)}


@shared_task(name="integration.extract_fireflies_context_injection")
def extract_fireflies_context_injection_task(injection_id: int):
    """
    Run Phase 2 pipeline: LLM extraction, object matching, action proposals.
    """
    from ai_agents.services.fireflies_context_pipeline import (
        FirefliesContextPipelineService,
    )

    logger.info(
        "Starting Celery task: extract_fireflies_context_injection for injection_id=%s",
        injection_id,
    )
    try:
        result = FirefliesContextPipelineService.process_injection(injection_id)
        return result
    except Exception as e:
        logger.error(
            "Failed Fireflies context extraction for injection %s: %s",
            injection_id,
            e,
            exc_info=True,
        )
        return {"status": "error", "error": str(e)}


@shared_task(name="integration.process_fireflies_webhook")
def process_fireflies_webhook_task(
    meeting_id: str, client_reference_id: Optional[str] = None
):
    """
    Process Fireflies webhook and fetch meeting transcript.
    Routes meeting through intake or directly to extraction based on user config.

    Args:
        meeting_id: Fireflies meeting/transcript ID
        client_reference_id: Optional custom reference ID from upload
    """
    from integration.models import FirefliesMeeting, FirefliesUserConfig
    from integration.services import FirefliesService

    logger.info(
        f"Starting Celery task: process_fireflies_webhook for meeting_id={meeting_id}"
    )

    try:
        meeting, created = FirefliesMeeting.objects.get_or_create(
            fireflies_id=meeting_id,
            defaults={
                "event_type": "transcription_completed",
                "client_reference_id": client_reference_id,
                "processing_status": "pending",
            },
        )

        if not created:
            if meeting.is_processed:
                logger.info(f"Meeting {meeting_id} already processed, skipping")
                return {
                    "status": "skipped",
                    "message": "Meeting already processed",
                }
            if meeting.processing_status == "processing":
                logger.info(
                    f"Meeting {meeting_id} already being processed, skipping duplicate"
                )
                return {
                    "status": "skipped",
                    "message": "Meeting already being processed",
                }

        meeting.processing_status = "processing"
        meeting.status = "intake_pending"
        meeting.save(update_fields=["processing_status", "status"])

        logger.info(
            f"Fetching transcript from Fireflies API for meeting_id={meeting_id}"
        )

        transcript_data = FirefliesService.fetch_transcript(meeting_id)

        if not transcript_data:
            meeting.processing_status = "failed"
            meeting.save(update_fields=["processing_status"])
            logger.error(f"Failed to fetch transcript for meeting {meeting_id}")
            return {
                "status": "error",
                "error": "Failed to fetch transcript from Fireflies",
            }

        logger.info(
            f"Transcript fetched successfully for meeting {meeting_id}, parsing data..."
        )

        parsed = FirefliesService.parse_transcript_data(transcript_data)

        from integration.services.fireflies_meeting_persistence import (
            save_meeting_from_parsed_data,
        )

        save_meeting_from_parsed_data(meeting, parsed)
        recorded_by = meeting.recorded_by
        meeting.save()

        #meeting dedup (±5 min + 2+ shared participants)
        from integration.services.fireflies_dedup import (
            find_duplicate_meeting,
            link_as_duplicate,
        )

        canonical = find_duplicate_meeting(meeting)
        if canonical:
            link_as_duplicate(meeting, canonical)
            logger.info(
                "Meeting %s is a duplicate of canonical %s — skipping intake/extraction",
                meeting.id,
                canonical.id,
            )
            return {
                "status": "skipped",
                "reason": "duplicate_meeting",
                "meeting_id": meeting.id,
                "canonical_meeting_id": canonical.id,
            }

        index_fireflies_participants_task.delay(meeting.id)

        logger.info(
            f"Meeting {meeting_id} saved to DB: title={meeting.title}, "
            f"transcript_length={len(meeting.transcript_text or '')}, "
            f"summary_length={len(meeting.summary or '')}, "
            f"recorded_by={recorded_by.id if recorded_by else 'None'}"
        )

        config = None
        if recorded_by:
            try:
                config = FirefliesUserConfig.objects.filter(user=recorded_by).first()
            except Exception:
                pass

        if config and not config.needs_intake and config.default_project:
            meeting.project = config.default_project
            meeting.status = "processing"
            meeting.save(update_fields=["project", "status"])
            logger.info(
                f"Meeting {meeting_id} auto-assigned to project "
                f"{config.default_project_id} (skipped intake for user {recorded_by.id})"
            )
            extract_meeting_action_items_task.delay(meeting.id)
        else:
            meeting.status = "intake_pending"
            meeting.save(update_fields=["status"])
            badge = _create_intake_badges_for_meeting(meeting, recorded_by)
            if badge:
                logger.info(
                    f"Meeting {meeting_id} set to intake_pending, "
                    f"intake badge created for user {recorded_by.id}"
                )
            else:
                logger.warning(
                    f"Meeting {meeting_id} set to intake_pending but no intake badge "
                    f"(no matching Scout user for organizer_email={meeting.organizer_email})"
                )

        return {
            "status": "success",
            "meeting_id": meeting.id,
            "message": "Meeting saved and routed",
        }

    except Exception as e:
        logger.error(f"Failed to process Fireflies webhook: {e}", exc_info=True)
        return {
            "status": "error",
            "error": str(e),
        }


def _create_intake_badges_for_meeting(meeting, recorded_by):
    """Create intake ActionItemBadges for the meeting's recorded-by user."""
    from django.contrib.contenttypes.models import ContentType

    from ai_agents.models import ActionItemBadge

    if not recorded_by:
        logger.warning(
            "No recorded_by user for meeting %s (organizer_email=%s); "
            "skipping intake badge creation",
            meeting.id,
            meeting.organizer_email,
        )
        return None

    ct = ContentType.objects.get_for_model(meeting)
    title = meeting.title or "Untitled Meeting"
    badge = ActionItemBadge.objects.create(
        badge_type="warning",
        description=f"New Fireflies meeting needs client assignment: {title}",
        rule_key="fireflies_intake",
        content_type=ct,
        object_id=meeting.pk,
        owner=recorded_by,
        source="fireflies",
        source_meeting=meeting,
        title=f"Intake: {title}",
        action_status="pending",
        priority="medium",
        confidence=1.0,
    )
    logger.info(
        "Created intake badge %s for user %s, meeting %s",
        badge.id, recorded_by.id, meeting.id,
    )
    from integration.services.fireflies_opportunity_intake import enrich_intake_badge_for_prospect

    enrich_intake_badge_for_prospect(meeting, badge)
    return badge


@shared_task(name="integration.extract_meeting_action_items")
@trace_celery_llm_task("celery_fireflies_extract", "fireflies_extraction")
def extract_meeting_action_items_task(meeting_id: int):
    """
    Extract action items from a Fireflies meeting transcript using LLM.

    Runs after intake is resolved (project assigned). Uses the extraction
    service to get structured action items, matches participants, routes
    by confidence, and creates ActionItemBadges.

    Args:
        meeting_id: Database ID of the FirefliesMeeting
    """
    from datetime import timedelta

    from django.contrib.contenttypes.models import ContentType

    from ai_agents.models import ActionItemBadge
    from integration.models import FirefliesMeeting
    from integration.services import (
        FirefliesExtractionService,
        FirefliesParticipantMatcher,
    )

    logger.info(
        f"Starting Celery task: extract_meeting_action_items for meeting_id={meeting_id}"
    )

    try:
        meeting = FirefliesMeeting.objects.select_related(
            "project", "recorded_by", "canonical_meeting"
        ).get(id=meeting_id)

        if meeting.canonical_meeting_id:
            logger.info(
                "Meeting %s is a duplicate of %s, skipping extraction",
                meeting_id,
                meeting.canonical_meeting_id,
            )
            return {
                "status": "skipped",
                "reason": "duplicate_meeting",
                "canonical_meeting_id": meeting.canonical_meeting_id,
            }

        if meeting.status == "disregarded":
            logger.info(f"Meeting {meeting_id} is disregarded, skipping extraction")
            return {"status": "skipped", "reason": "meeting_disregarded"}

        meeting.status = "processing"
        meeting.save(update_fields=["status"])

        from django.contrib.contenttypes.models import ContentType
        meeting_ct = ContentType.objects.get_for_model(meeting)

        items = FirefliesExtractionService.extract_action_items(meeting_id)
        action_items, clarification_items = (
            FirefliesExtractionService.route_by_confidence(items)
        )

        now = timezone.now()
        expires_default = now + timedelta(days=5)

        created_count = 0
        external_count = 0
        clarification_count = 0

        for item in action_items:
            assignee_name = item.get("assignee", "")
            matched_user = FirefliesParticipantMatcher.match_participant(
                assignee_name
            ) if assignee_name else None

            if item.get("is_external"):
                owner = meeting.recorded_by
                priority = "medium"
            else:
                owner = matched_user or meeting.recorded_by
                priority = item.get("priority", "medium")

            if not owner:
                logger.warning(
                    "No owner for action item '%s' in meeting %s, skipping",
                    item.get("title", "")[:50], meeting_id,
                )
                continue

            title = item.get("title", "Untitled Action Item")
            badge = ActionItemBadge.objects.create(
                badge_type="warning",
                description=item.get("description", ""),
                rule_key=fireflies_action_item_rule_key(meeting.pk, title),
                content_type=meeting_ct,
                object_id=meeting.pk,
                owner=owner,
                source="fireflies",
                source_meeting=meeting,
                title=title,
                suggested_assignee=assignee_name,
                is_external=item.get("is_external", False),
                priority=priority,
                confidence=item.get("confidence", 0.8),
                action_status="pending",
                expires_at=expires_default,
                action_type=item.get("action_type") or "",
                extracted_estimated_hours=item.get("estimated_hours"),
                extracted_task_type=item.get("task_type") or "",
                extracted_deadline=item.get("deadline"),
                needs_visual_context=item.get("needs_visual_context", False),
            )
            created_count += 1
            if item.get("is_external"):
                external_count += 1

            owner_name = owner.name if owner else "unknown"
            logger.debug(
                "Created action badge %s: '%s' -> %s (conf=%.2f)",
                badge.id, badge.title[:50], owner_name, badge.confidence,
            )

        for item in clarification_items:
            owner = meeting.recorded_by or None
            if not owner:
                continue

            options_text = item.get("description", "")
            clarification_count += 1

            clar_title = item.get("title", "")[:120]
            badge = ActionItemBadge.objects.create(
                badge_type="bravo",
                description=options_text,
                rule_key=fireflies_clarification_rule_key(meeting.pk, clar_title),
                content_type=meeting_ct,
                object_id=meeting.pk,
                owner=owner,
                source="bravo",
                source_meeting=meeting,
                title=f"Bravo needs help: {item.get('title', '')[:120]}",
                suggested_assignee=item.get("assignee", ""),
                confidence=item.get("confidence", 0.6),
                action_status="pending",
                expires_at=expires_default,
            )
            logger.debug("Created clarification badge %s", badge.id)

        meeting.status = "processed"
        meeting.is_processed = True
        meeting.save(update_fields=["status", "is_processed"])

        logger.info(
            f"Extraction complete for meeting {meeting_id}: "
            f"{created_count} action badges ({external_count} external), "
            f"{clarification_count} clarification badges"
        )

        return {
            "status": "success",
            "meeting_id": meeting_id,
            "action_items_created": created_count,
            "external_items": external_count,
            "clarifications": clarification_count,
        }

    except FirefliesMeeting.DoesNotExist:
        logger.error(f"Meeting {meeting_id} not found")
        return {"status": "error", "error": "Meeting not found"}
    except Exception as e:
        logger.error(
            f"Failed to extract action items for meeting {meeting_id}: {e}",
            exc_info=True,
        )
        return {"status": "error", "error": str(e)}


# ============================================================================
# Phase 4: Badge Lifecycle Tasks
# ============================================================================


@shared_task(name="integration.generate_daily_digest")
def generate_daily_digest_task():
    """
    Generate daily digest badges for all users with unresolved action items.

    Runs at 5 PM via Celery beat. Creates one summary ActionItemBadge per user
    listing all unresolved items grouped by meeting.
    """
    from collections import defaultdict
    from django.contrib.contenttypes.models import ContentType

    from ai_agents.models import ActionItemBadge
    from user.models import User

    logger.info("Starting daily digest generation")

    pending = ActionItemBadge.objects.filter(
        action_status__in=("pending", "snoozed"),
        resolved_at__isnull=True,
        source="fireflies",
    ).select_related("owner", "source_meeting")

    user_meetings = defaultdict(lambda: defaultdict(list))
    for badge in pending:
        if badge.owner:
            meeting_id = badge.source_meeting_id
            user_meetings[badge.owner_id][meeting_id].append(badge)

    created = 0
    for user_id, meetings in user_meetings.items():
        user = User.objects.filter(id=user_id).first()
        if not user:
            continue

        total_items = sum(len(badges) for badges in meetings.values())
        meeting_count = len(meetings)

        meeting_lines = []
        for meeting_id, badges in meetings.items():
            first_badge = badges[0]
            meeting_title = (
                first_badge.source_meeting.title
                if first_badge.source_meeting
                else "Unknown Meeting"
            )
            meeting_lines.append(
                f"  {meeting_title} \u2014 {len(badges)} items"
            )

        description = (
            f"You have {total_items} unresolved action items from "
            f"{meeting_count} meetings.\n"
        ) + "\n".join(meeting_lines)

        day = timezone.now().strftime("%B %d")
        user_ct = ContentType.objects.get_for_model(User)
        badge = ActionItemBadge.objects.create(
            badge_type="info",
            description=description,
            rule_key="daily_digest",
            content_type=user_ct,
            object_id=user.pk,
            owner=user,
            source="fireflies",
            title=f"Daily Digest \u2014 {day}",
            action_status="pending",
            priority="low",
            confidence=1.0,
        )
        created += 1

    logger.info(f"Generated {created} daily digest badges")
    return {"status": "success", "digests_created": created}


@shared_task(name="integration.expire_old_badges")
def expire_old_badges_task():
    """
    Auto-dismiss ActionItemBadges older than 5 days.

    Runs daily via Celery beat.
    """
    from datetime import timedelta

    from ai_agents.models import ActionItemBadge
    from django.utils import timezone as _tz

    logger.info("Starting badge expiration check")

    cutoff = _tz.now() - timedelta(days=5)
    expired = ActionItemBadge.objects.filter(
        action_status__in=("pending", "snoozed"),
        resolved_at__isnull=True,
        created_at__lt=cutoff,
    )

    count = 0
    for badge in expired:
        badge.action_status = "expired"
        badge.resolve(method="auto", note="Auto-dismissed after 5 days")
        badge.save(update_fields=["action_status", "resolved_at", "resolution_method", "resolution_note", "updated_at"])
        count += 1

    logger.info(f"Expired {count} old badges")
    return {"status": "success", "expired_count": count}


@shared_task(name="integration.escalate_stale_badges")
def escalate_stale_badges_task():
    """
    Escalate unresolved high/low-priority ActionItemBadges that exceed thresholds.

    - High priority / critical badges unresolved > 2 days -> escalate
    - Medium/low priority badges unresolved > 5 days -> escalate

    Runs every 30 minutes via Celery beat.
    """
    from datetime import timedelta

    from ai_agents.models import ActionItemBadge
    from user.models import User

    logger.info("Starting badge escalation check")

    now = timezone.now()
    critical_cutoff = now - timedelta(days=2)
    warning_cutoff = now - timedelta(days=5)

    critical = ActionItemBadge.objects.filter(
        action_status="pending",
        resolved_at__isnull=True,
        escalated=False,
        priority="high",
        created_at__lt=critical_cutoff,
    ).select_related("owner")

    warning = ActionItemBadge.objects.filter(
        action_status="pending",
        resolved_at__isnull=True,
        escalated=False,
        priority__in=("medium", "low"),
        created_at__lt=warning_cutoff,
    ).select_related("owner")

    escalated_count = 0

    for badge_set in (critical, warning):
        for badge in badge_set:
            from django.conf import settings
            manager_id = getattr(settings, "BADGE_ESCALATION_MANAGER_ID", None)
            manager = None
            if manager_id:
                manager = User.objects.filter(id=manager_id, is_active=True).first()

            if not manager:
                logger.debug(
                    "No escalation manager configured for badge %s", badge.id
                )
                continue

            badge.escalate(manager)
            escalated_count += 1
            logger.info(
                "Escalated badge %s to user %s (priority=%s, age=%s)",
                badge.id, manager.name, badge.priority, badge.hours_open,
            )

    logger.info(f"Escalated {escalated_count} stale badges")
    return {"status": "success", "escalated_count": escalated_count}


# ============================================================================
# Phase 4.2: Weekly/Daily Agenda Tasks
# ============================================================================


@shared_task(name="integration.generate_weekly_agenda")
def generate_weekly_agenda_task():
    """
    Generate full weekly agenda badges for all active users.

    Runs Monday 7 AM via Celery beat.
    """
    return _generate_agenda("full", "weekly_agenda")


@shared_task(name="integration.generate_daily_agenda")
def generate_daily_agenda_task():
    """
    Generate lite daily agenda badges for all active users.

    Runs Tue-Fri 8 AM via Celery beat.
    """
    return _generate_agenda("lite", "daily_agenda")


def _generate_agenda(scope, rule_key):
    from django.contrib.contenttypes.models import ContentType

    from ai_agents.models import ActionItemBadge
    from integration.services.agenda import WeeklyAgendaService
    from user.models import User

    logger.info("Starting %s agenda generation", scope)
    today = timezone.now().date()

    users = User.objects.filter(is_active=True)
    created = 0

    for user in users:
        already_exists = ActionItemBadge.objects.filter(
            owner=user, rule_key=rule_key, created_at__date=today,
        ).exists()
        if already_exists:
            continue

        if scope == "full":
            agenda = WeeklyAgendaService.build_full_agenda(user)
        else:
            agenda = WeeklyAgendaService.build_lite_agenda(user)

        if not WeeklyAgendaService.has_actionable_items(agenda):
            continue

        text = WeeklyAgendaService.format_agenda_text(agenda, scope)
        title_prefix = "Weekly Agenda" if scope == "full" else "Daily Briefing"
        day_str = timezone.now().strftime("%B %d")

        user_ct = ContentType.objects.get_for_model(User)
        ActionItemBadge.objects.create(
            badge_type="info",
            description=text,
            rule_key=rule_key,
            content_type=user_ct,
            object_id=user.pk,
            owner=user,
            source="bravo",
            title=f"{title_prefix} — {day_str}",
            action_status="pending",
            priority="low",
            confidence=1.0,
        )
        created += 1

    logger.info("Generated %d %s agenda badges", created, scope)
    return {"status": "success", "agendas_created": created}
