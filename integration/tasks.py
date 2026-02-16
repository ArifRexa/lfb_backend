"""
Celery tasks for integration app.
Handles periodic message fetching and other background tasks.
"""
from celery import shared_task
import asyncio
import logging

from project.constants import TaskStatusChoices

logger = logging.getLogger(__name__)


# ============================================================================
# Slack Tasks
# ============================================================================

@shared_task(name='integration.fetch_slack_messages')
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
            'status': 'success',
            'messages_fetched': total_messages,
        }

    except Exception as e:
        logger.error(f"Celery task failed: {e}", exc_info=True)
        return {
            'status': 'error',
            'error': str(e),
        }


@shared_task(name='integration.fetch_channel_messages')
def fetch_channel_messages_task(channel_id: int):
    """
    Fetch messages for a specific channel.
    Can be triggered manually or scheduled for specific channels.

    Args:
        channel_id: Database ID of the SlackChannel to fetch messages from
    """
    from integration.models import SlackChannel
    from integration.services import SlackMessageFetcherService

    logger.info(f"Starting Celery task: fetch_channel_messages for channel_id={channel_id}")

    try:
        channel = SlackChannel.objects.select_related('account').get(
            id=channel_id,
            is_active=True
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
            'status': 'success',
            'channel_id': channel_id,
            'channel_name': channel.channel_name,
            'messages_fetched': messages_count,
        }

    except SlackChannel.DoesNotExist:
        logger.error(f"Channel with id={channel_id} not found")
        return {
            'status': 'error',
            'error': f'Channel with id={channel_id} not found',
        }
    except Exception as e:
        logger.error(f"Celery task failed: {e}", exc_info=True)
        return {
            'status': 'error',
            'error': str(e),
        }


# ============================================================================
# Gmail Tasks
# ============================================================================

@shared_task(name='integration.fetch_gmail_messages')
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
            is_processed_by_ai=False,
            is_indexed=False,
            is_active=True
        )

        pipeline_count = 0
        for email_obj in new_emails:
            process_new_email_pipeline_task.delay(email_obj.id)
            pipeline_count += 1

        logger.info(f"Queued {pipeline_count} emails for full pipeline processing")

        return {
            'status': 'success',
            'emails_fetched': total_emails,
            'pipeline_queued': pipeline_count,
        }

    except Exception as e:
        logger.error(f"Celery task failed: {e}", exc_info=True)
        return {
            'status': 'error',
            'error': str(e),
        }


@shared_task(name='integration.fetch_emails_for_sender')
def fetch_emails_for_sender_task(sender_id: int, max_results: int = 50):
    """
    Fetch emails for a specific sender (ProjectGmailSender).
    Triggered when a new sender is connected to a project.

    Args:
        sender_id: Database ID of the ProjectGmailSender
        max_results: Maximum number of emails to fetch
    """
    from integration.models import ProjectGmailSender
    from integration.services import GmailMessageFetcherService

    logger.info(f"Starting Celery task: fetch_emails_for_sender for sender_id={sender_id}")

    try:
        project_sender = ProjectGmailSender.objects.select_related(
            'gmail_account', 'project'
        ).get(
            id=sender_id,
            is_active=True
        )

        # Run async function in event loop
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

        emails_count = loop.run_until_complete(
            GmailMessageFetcherService.fetch_and_store_emails_for_sender(
                project_sender,
                max_results=max_results
            )
        )

        loop.close()

        logger.info(
            f"Celery task completed: fetched {emails_count} emails "
            f"from sender {project_sender.sender_email}"
        )

        # Queue full pipeline for new emails (attachments + Meilisearch + AI)
        from integration.models import GmailEmail
        new_emails = GmailEmail.objects.filter(
            project_sender=project_sender,
            is_processed_by_ai=False,
            is_indexed=False,
            is_active=True
        )

        pipeline_count = 0
        for email_obj in new_emails:
            process_new_email_pipeline_task.delay(email_obj.id)
            pipeline_count += 1

        return {
            'status': 'success',
            'sender_id': sender_id,
            'sender_email': project_sender.sender_email,
            'emails_fetched': emails_count,
            'pipeline_queued': pipeline_count,
        }

    except ProjectGmailSender.DoesNotExist:
        logger.error(f"Sender with id={sender_id} not found")
        return {
            'status': 'error',
            'error': f'Sender with id={sender_id} not found',
        }
    except Exception as e:
        logger.error(f"Celery task failed: {e}", exc_info=True)
        return {
            'status': 'error',
            'error': str(e),
        }


@shared_task(name='integration.process_email_with_ai')
def process_email_with_ai_task(email_id: int):
    """
    Process a Gmail email with AI agents:
    1. Task agent - creates/updates tasks
    2. Sales order agent - creates sales orders

    Args:
        email_id: Database ID of the GmailEmail to process
    """
    from integration.models import GmailEmail
    from ai_agents.agents.gmail_project_task_agent import run_gmail_task_agent
    from ai_agents.agents.gmail_sales_order_agent import run_gmail_sales_order_agent
    from project.models import Task

    logger.info(f"Starting Celery task: process_email_with_ai for email_id={email_id}")

    try:
        email = GmailEmail.objects.select_related(
            'project_sender', 'project_sender__project',
            'gmail_account', 'client', 'project',
        ).get(
            id=email_id,
            is_active=True
        )

        # Resolve project: direct link (service account) or via project_sender (OAuth)
        project = email.project or (
            email.project_sender.project if email.project_sender else None
        )

        if not project:
            logger.warning(f"Email {email_id} is not linked to a project. Skipping AI processing.")
            return {
                'status': 'skipped',
                'reason': 'Email not linked to project',
            }

        # Resolve client: direct link or via project
        client = email.client or getattr(project, 'client', None)

        # Mark email as processing
        email.processing_status = GmailEmail.PROCESSING
        email.save(update_fields=['processing_status'])

        # Get existing tasks for the project (with dependency information)
        existing_tasks = Task.objects.filter(
            project=project,
        ).order_by('-created_at')

        # Format tasks with dependency information
        formatted_tasks = []
        for task in existing_tasks:
            task_data = {
                'id': task.id,
                'name': task.name,
                'description': task.description,
                'status': task.status,
                'priority': task.priority,
                'is_ai_generated': task.is_ai_generated,
                'depends_on_task_id': task.depends_on.id if task.depends_on else None,
                'dependent_status': task.dependent_status if task.depends_on else None,
            }

            # Add dependency task details
            if task.depends_on:
                task_data['depends_on_task'] = {
                    "id": task.depends_on.id,
                    "name": task.depends_on.name,
                    "status": task.depends_on.status,
                }

            # Add parent task details (for subtasks)
            if task.parent:
                task_data['parent_task'] = {
                    "id": task.parent.id,
                    "name": task.parent.name,
                    "status": task.parent.status,
                }

            formatted_tasks.append(task_data)

        # Prepare email data for agents
        email_data = {
            'user': email.sender_name or email.sender_email,
            'email': email.sender_email,
            'subject': email.subject,
            'body': email.body_text or email.body_html or '',
            'received_at': email.received_at.isoformat() if email.received_at else None,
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
        sales_order_result = {"success": False, "skipped": True, "reason": "No client linked"}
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
            logger.info(f"Skipping sales order agent for email {email_id} (no client linked)")

        # ==================================================
        # Combine Results
        # ==================================================
        combined_result = {
            'task_agent': task_agent_result,
            'sales_order_agent': sales_order_result,
        }

        # Mark email as completed and store result
        email.processing_status = GmailEmail.COMPLETED
        email.is_processed_by_ai = True
        email.ai_processing_result = combined_result
        email.save(update_fields=['processing_status', 'is_processed_by_ai', 'ai_processing_result'])

        logger.info(
            f"AI processing completed for email {email_id}: "
            f"Tasks={task_agent_result.get('success', False)}, "
            f"Orders={sales_order_result.get('success', False)}"
        )

        return {
            'status': 'success',
            'email_id': email_id,
            'project_id': project.id,
            'project_name': project.name,
            'task_agent_success': task_agent_result.get('success', False),
            'sales_order_agent_success': sales_order_result.get('success', False),
            'result': combined_result,
        }

    except GmailEmail.DoesNotExist:
        logger.error(f"Email with id={email_id} not found")
        return {
            'status': 'error',
            'error': f'Email with id={email_id} not found',
        }
    except Exception as e:
        logger.error(f"AI processing failed for email {email_id}: {e}", exc_info=True)

        # Mark email as failed
        try:
            email = GmailEmail.objects.get(id=email_id)
            email.processing_status = GmailEmail.FAILED
            email.ai_processing_result = {
                'error': str(e),
                'error_type': type(e).__name__,
            }
            email.save(update_fields=['processing_status', 'ai_processing_result'])
        except:
            pass

        return {
            'status': 'error',
            'error': str(e),
        }


@shared_task(name='integration.process_gmail_pubsub_notification')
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
        gmail_account = GmailAccount.objects.get(
            id=gmail_account_id,
            is_active=True
        )

        # Run async function in event loop
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

        result = loop.run_until_complete(
            GmailMessageFetcherService.process_pubsub_notification(
                gmail_account,
                new_history_id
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
            'status': 'success',
            'gmail_account': gmail_account.email_address,
            'new_messages': result['new_messages'],
            'matched_senders': result['matched_senders'],
            'emails_stored': result['emails_stored'],
            'ai_processing_queued': len(result['emails_queued_for_ai']),
        }

    except GmailAccount.DoesNotExist:
        logger.error(f"Gmail account with id={gmail_account_id} not found")
        return {
            'status': 'error',
            'error': f'Gmail account with id={gmail_account_id} not found',
        }
    except Exception as e:
        logger.error(f"Pub/Sub notification processing failed: {e}", exc_info=True)
        return {
            'status': 'error',
            'error': str(e),
        }


# ============================================================================
# Billing Email Processing Tasks
# ============================================================================

@shared_task(name='integration.process_billing_emails')
def process_billing_emails_task():
    """
    Periodic Celery task to process billing emails from all billing accounts.
    Runs every hour to check for new vendor invoices.

    Configure in settings.py CELERY_BEAT_SCHEDULE:

    'process-billing-emails': {
        'task': 'integration.process_billing_emails',
        'schedule': crontab(minute=0),  # Every hour at :00
    },
    """
    from integration.models import GmailAccount
    from billing.services.billing_email_processor import BillingEmailProcessorService

    logger.info("Starting Celery task: process_billing_emails")

    try:
        # Get all billing accounts
        billing_accounts = GmailAccount.objects.filter(
            is_billing_account=True,
            is_active=True
        )

        if not billing_accounts.exists():
            logger.info("No billing accounts configured. Skipping.")
            return {
                'status': 'skipped',
                'reason': 'No billing accounts configured',
            }

        total_emails = 0
        total_bills = 0
        errors = []

        for account in billing_accounts:
            try:
                # Run async function in event loop
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)

                result = loop.run_until_complete(
                    BillingEmailProcessorService().process_billing_emails(account)
                )

                loop.close()

                total_emails += result.get('emails_processed', 0)
                total_bills += result.get('bills_created', 0)

                logger.info(
                    f"Processed billing emails for {account.email_address}: "
                    f"{result.get('emails_processed', 0)} emails, "
                    f"{result.get('bills_created', 0)} bills created"
                )

            except Exception as e:
                logger.error(
                    f"Failed to process billing emails for {account.email_address}: {e}",
                    exc_info=True
                )
                errors.append({
                    'account': account.email_address,
                    'error': str(e),
                })

        logger.info(
            f"Billing email task completed: "
            f"{total_emails} emails processed, {total_bills} bills created"
        )

        return {
            'status': 'success',
            'accounts_processed': len(billing_accounts),
            'emails_processed': total_emails,
            'bills_created': total_bills,
            'errors': errors,
        }

    except Exception as e:
        logger.error(f"Billing email task failed: {e}", exc_info=True)
        return {
            'status': 'error',
            'error': str(e),
        }


@shared_task(name='integration.process_single_billing_account')
def process_single_billing_account_task(account_id: int):
    """
    Process billing emails for a single account.
    Can be triggered manually via API or scheduled.

    Args:
        account_id: Database ID of the GmailAccount
    """
    from integration.models import GmailAccount
    from billing.services.billing_email_processor import BillingEmailProcessorService

    logger.info(f"Starting Celery task: process_single_billing_account for account_id={account_id}")

    try:
        account = GmailAccount.objects.get(
            id=account_id,
            is_billing_account=True,
            is_active=True
        )

        # Run async function in event loop
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

        result = loop.run_until_complete(
            BillingEmailProcessorService().process_billing_emails(account)
        )

        loop.close()

        logger.info(
            f"Processed billing emails for {account.email_address}: "
            f"{result.get('emails_processed', 0)} emails, "
            f"{result.get('bills_created', 0)} bills created"
        )

        return {
            'status': 'success',
            'account': account.email_address,
            'emails_processed': result.get('emails_processed', 0),
            'bills_created': result.get('bills_created', 0),
            'warnings': result.get('warnings', []),
            'errors': result.get('errors', []),
        }

    except GmailAccount.DoesNotExist:
        logger.error(f"Billing account with id={account_id} not found")
        return {
            'status': 'error',
            'error': f'Billing account with id={account_id} not found',
        }
    except Exception as e:
        logger.error(f"Billing account processing failed: {e}", exc_info=True)
        return {
            'status': 'error',
            'error': str(e),
        }


@shared_task(name='integration.process_new_email_pipeline')
def process_new_email_pipeline_task(email_id: int):
    """
    Full processing pipeline for a new email:
    1. Download attachments → save as Assets → index in Meilisearch (library_assets via signal)
    2. Index email content in Meilisearch (email_messages)
    3. Run existing AI processing if project-linked
    """
    from integration.models import GmailEmail
    from integration.services import GmailAttachmentService
    from integration.search import add_or_update_email_document
    from integration.search.types import EmailDocument

    logger.info(f"Starting email pipeline for email_id={email_id}")

    try:
        email = GmailEmail.objects.select_related(
            'gmail_account', 'project_sender', 'project_sender__project',
            'client', 'project', 'email_thread',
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
                email.save(update_fields=['attachments_metadata'])
                logger.info(f"Saved {len(saved_attachments)} attachments for email {email_id}")
            except Exception as e:
                logger.error(f"Attachment download failed for email {email_id}: {e}", exc_info=True)

        # Step 2: Index email content in Meilisearch
        try:
            # Build attachment metadata from saved attachments
            attachments_metadata = email.attachments_metadata or []
            attachment_names = " ".join(
                a.get("filename", "") for a in attachments_metadata if a.get("filename")
            )
            attachment_types = [
                a.get("mime_type", "") for a in attachments_metadata if a.get("mime_type")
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
            email.save(update_fields=['is_indexed'])
            logger.info(f"Indexed email {email_id} in Meilisearch")
        except Exception as e:
            logger.error(f"Meilisearch indexing failed for email {email_id}: {e}", exc_info=True)

        # Step 3: Queue AI processing if project-linked
        project = email.project or (email.project_sender.project if email.project_sender else None)
        if project:
            process_email_with_ai_task.delay(email_id)
            logger.info(f"Queued AI processing for email {email_id}")

        return {
            'status': 'success',
            'email_id': email_id,
            'attachments_saved': len(email.attachments_metadata),
            'indexed': email.is_indexed,
            'ai_queued': project is not None,
        }

    except GmailEmail.DoesNotExist:
        logger.error(f"Email {email_id} not found for pipeline")
        return {'status': 'error', 'error': f'Email {email_id} not found'}
    except Exception as e:
        logger.error(f"Email pipeline failed for {email_id}: {e}", exc_info=True)
        return {'status': 'error', 'error': str(e)}


@shared_task(name='integration.process_service_account_pubsub')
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
            'status': 'success',
            **result,
        }

    except ServiceAccountConfig.DoesNotExist:
        logger.error(f"ServiceAccountConfig {config_id} not found")
        return {'status': 'error', 'error': f'Config {config_id} not found'}
    except Exception as e:
        logger.error(f"Service account pubsub failed: {e}", exc_info=True)
        return {'status': 'error', 'error': str(e)}


@shared_task(name='integration.renew_gmail_watches')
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
            f"Watch renewal completed: {result['renewed']} renewed, {result['failed']} failed"
        )

        return {
            'status': 'success',
            'total': result['total'],
            'renewed': result['renewed'],
            'failed': result['failed'],
            'errors': result['errors'],
        }

    except Exception as e:
        logger.error(f"Watch renewal task failed: {e}", exc_info=True)
        return {
            'status': 'error',
            'error': str(e),
        }
