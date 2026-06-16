"""
Celery tasks for integration app.
Handles periodic message fetching and other background tasks.
"""

import asyncio
import logging
from typing import Optional

from celery import shared_task

from integration.models.fireflies import FirefliesMeeting

logger = logging.getLogger(__name__)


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
    to create DemandSignal records for the replenishment system.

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
def process_email_with_ai_task(email_id: int):
    """
    Process a Gmail email with AI agents:
    1. Task agent - creates/updates tasks
    2. Sales order agent - creates sales orders

    Args:
        email_id: Database ID of the GmailEmail to process
    """
    from ai_agents.agents.gmail_project_task_agent import run_gmail_task_agent
    from ai_agents.agents.gmail_sales_order_agent import run_gmail_sales_order_agent
    from integration.models import GmailEmail, ProcessingStatus
    from project.models import Task

    logger.info(f"Starting Celery task: process_email_with_ai for email_id={email_id}")

    try:
        email = GmailEmail.objects.select_related(
            "gmail_account",
            "client",
            "project",
        ).get(id=email_id, is_active=True)

        # Resolve project from direct link
        project = email.project

        if not project:
            logger.warning(
                f"Email {email_id} is not linked to a project. Skipping AI processing."
            )
            return {
                "status": "skipped",
                "reason": "Email not linked to project",
            }

        # Resolve client: direct link or via project
        client = email.client or getattr(project, "client", None)

        # Mark email as processing
        email.processing_status = ProcessingStatus.PROCESSING
        email.save(update_fields=["processing_status"])

        # Get existing tasks for the project (with dependency information)
        existing_tasks = Task.objects.filter(
            project=project,
        ).order_by("-created_at")

        # Format tasks with dependency information
        formatted_tasks = []
        for task in existing_tasks:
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

            # Add dependency task details
            if task.depends_on:
                task_data["depends_on_task"] = {
                    "id": task.depends_on.id,
                    "name": task.depends_on.name,
                    "status": task.depends_on.status,
                }

            # Add parent task details (for subtasks)
            if task.parent:
                task_data["parent_task"] = {
                    "id": task.parent.id,
                    "name": task.parent.name,
                    "status": task.parent.status,
                }

            formatted_tasks.append(task_data)

        # Prepare email data for agents
        email_data = {
            "user": email.sender_name or email.sender_email,
            "email": email.sender_email,
            "subject": email.subject,
            "body": email.body_text or email.body_html or "",
            "received_at": email.received_at.isoformat() if email.received_at else None,
        }

        # ==================================================
        # AGENT 1: Task Agent (existing functionality)
        # ==================================================
        logger.info(f"Running GmailProjectTaskAgent for email {email_id}...")
        task_agent_result = run_gmail_task_agent(
            project_id=project.id,
            project_name=project.name,
            email=email_data,
            existing_tasks=formatted_tasks,
        )

        # ==================================================
        # AGENT 2: Sales Order Agent (requires client)
        # ==================================================
        sales_order_result = {
            "success": False,
            "skipped": True,
            "reason": "No client linked",
        }
        if client:
            logger.info(f"Running GmailSalesOrderAgent for email {email_id}...")
            sales_order_result = run_gmail_sales_order_agent(
                email=email_data,
                client_id=client.id,
                project_id=project.id,
                project_name=project.name,
                email_id=email.id,
            )
        else:
            logger.info(
                f"Skipping sales order agent for email {email_id} (no client linked)"
            )

        # ==================================================
        # Combine Results
        # ==================================================
        combined_result = {
            "task_agent": task_agent_result,
            "sales_order_agent": sales_order_result,
        }

        # Mark email as completed and store result
        email.processing_status = ProcessingStatus.COMPLETED
        email.is_processed_by_ai = True
        email.ai_processing_result = combined_result
        email.save(
            update_fields=[
                "processing_status",
                "is_processed_by_ai",
                "ai_processing_result",
            ]
        )

        logger.info(
            f"AI processing completed for email {email_id}: "
            f"Tasks={task_agent_result.get('success', False)}, "
            f"Orders={sales_order_result.get('success', False)}"
        )

        return {
            "status": "success",
            "email_id": email_id,
            "project_id": project.id,
            "project_name": project.name,
            "task_agent_success": task_agent_result.get("success", False),
            "sales_order_agent_success": sales_order_result.get("success", False),
            "result": combined_result,
        }

    except GmailEmail.DoesNotExist:
        logger.error(f"Email with id={email_id} not found")
        return {
            "status": "error",
            "error": f"Email with id={email_id} not found",
        }
    except Exception as e:
        logger.error(f"AI processing failed for email {email_id}: {e}", exc_info=True)

        # Mark email as failed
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

        return {
            "status": "error",
            "error": str(e),
        }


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
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                saved_attachments = loop.run_until_complete(
                    GmailAttachmentService.download_and_save_all_attachments(
                        email.gmail_account,
                        email.message_id,
                        email_context=email_context,
                    )
                )
                loop.close()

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

        return {
            "status": "success",
            "email_id": email_id,
            "attachments_saved": len(email.attachments_metadata or []),
            "indexed": email.is_indexed,
            "ai_queued": ai_queued,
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

        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

        if needs_retry:
            # Only re-download the ones that failed
            saved = loop.run_until_complete(
                GmailAttachmentService.download_and_save_all_attachments(
                    email.gmail_account,
                    email.message_id,
                    attachments=needs_retry,
                    email_context=email_context,
                )
            )
        else:
            # No metadata at all — re-fetch everything
            saved = loop.run_until_complete(
                GmailAttachmentService.download_and_save_all_attachments(
                    email.gmail_account,
                    email.message_id,
                    email_context=email_context,
                )
            )

        loop.close()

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


@shared_task(name="integration.process_fireflies_webhook")
def process_fireflies_webhook_task(
    meeting_id: str, client_reference_id: Optional[str] = None
):
    """
    Process Fireflies webhook and fetch meeting transcript.
    This task is triggered when Fireflies sends a webhook notification.

    Args:
        meeting_id: Fireflies meeting/transcript ID
        client_reference_id: Optional custom reference ID from upload
    """
    from integration.models import FirefliesMeeting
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
        meeting.save(update_fields=["processing_status"])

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

        meeting.title = parsed.get("title")
        meeting.meeting_date = parsed.get("meeting_date")
        meeting.meeting_url = parsed.get("meeting_url")
        meeting.duration_minutes = parsed.get("duration_minutes")
        meeting.transcript_text = parsed.get("transcript_text")
        meeting.transcript_json = parsed.get("transcript_json")
        meeting.summary = parsed.get("summary")
        meeting.action_items = parsed.get("action_items")
        meeting.questions = parsed.get("questions")
        meeting.topics = parsed.get("topics")
        meeting.participants = parsed.get("participants")
        meeting.organizer_email = parsed.get("organizer_email")
        meeting.recording_url = parsed.get("recording_url")

        meeting.save()

        logger.info(
            f"Meeting {meeting_id} saved to DB: title={meeting.title}, "
            f"transcript_length={len(meeting.transcript_text or '')}, "
            f"summary_length={len(meeting.summary or '')}"
        )

        process_fireflies_transcript_task.delay(meeting.id)

        logger.info(f"Meeting {meeting_id} saved and queued for transcript processing")

        return {
            "status": "success",
            "meeting_id": meeting.id,
            "message": "Meeting saved and queued for processing",
        }

    except Exception as e:
        logger.error(f"Failed to process Fireflies webhook: {e}", exc_info=True)
        return {
            "status": "error",
            "error": str(e),
        }


@shared_task(name="integration.process_fireflies_transcript")
def process_fireflies_transcript_task(meeting_id: int):
    """
    Process Fireflies transcript with AI for order intake.
    This task triggers the Order Intake Agent to analyze the transcript and create orders.

    Args:
        meeting_id: Database ID of the FirefliesMeeting to process
    """
    logger.info(
        f"Starting Celery task: process_fireflies_transcript for meeting_id={meeting_id}"
    )

    try:
        # Trigger the order intake processing
        order_intake_result = process_order_intake_task.delay(meeting_id)

        logger.info(
            f"Order intake processing triggered for meeting {meeting_id}, "
            f"task_id={order_intake_result.id}"
        )

        return {
            "status": "success",
            "meeting_id": meeting_id,
            "order_intake_task_id": order_intake_result.id,
            "message": "Order intake processing queued",
        }

    except FirefliesMeeting.DoesNotExist:
        logger.error(f"Meeting {meeting_id} not found")
        return {
            "status": "error",
            "error": "Meeting not found",
        }
    except Exception as e:
        logger.error(f"Failed to process Fireflies transcript: {e}", exc_info=True)

        try:
            meeting = FirefliesMeeting.objects.get(id=meeting_id)
            meeting.processing_status = "failed"
            meeting.save(update_fields=["processing_status"])
        except Exception:
            pass

        return {
            "status": "error",
            "error": str(e),
        }
