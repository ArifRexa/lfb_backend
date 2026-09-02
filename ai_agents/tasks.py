"""
Celery tasks for AI agent execution.

These tasks handle scheduled and on-demand execution of AI agents.
"""

import logging
import time

from celery import shared_task
from django.db.models import Q
from django.utils import timezone

from ai_agents.observability.celery_trace import trace_celery_llm_task

logger = logging.getLogger(__name__)


@shared_task(
    name="ai_agents.run_slack_project_task_agent",
    bind=True,
    max_retries=3,
    default_retry_delay=300,  # 5 minutes
)
@trace_celery_llm_task("celery_slack_project_task", "slack_project_task")
def run_slack_project_task_agent_task(self):
    """
    Main Celery task to analyze Slack messages for all active projects.

    Workflow:
    1. Get all active projects with connected Slack channels
    2. For each project:
        a. Save current last_message_ts (before fetching)
        b. Fetch NEW messages directly from Slack API (using last_message_ts as oldest)
        c. Save fetched messages to database
        d. Get the newly saved messages (newer than old last_message_ts)
        e. Get existing tasks for the project
        f. Call AI agent with messages + tasks
        g. Agent analyzes and creates/updates tasks based on conversations
        h. last_message_ts is automatically updated by the fetch service

    Runs every 30 minutes via Celery Beat (configured in settings.py)
    """
    try:
        logger.info("🤖 Starting Slack Project Task Agent for all active projects")

        from ai_agents.agents.slack_project_task_agent import SlackProjectTaskAgent
        from integration.models.slack import ProjectSlackChannel, SlackMessage

        # Get all active projects with Slack channel connections
        project_links = ProjectSlackChannel.objects.filter(
            ~Q(project__status__in=["pending", "completed", "cancelled", "archived"]),
            slack_channel__is_monitoring=True,
            slack_channel__is_active=True,
        ).select_related("project", "slack_channel", "slack_channel__account")

        if not project_links.exists():
            logger.info("No active projects with Slack channels found")
            return {
                "status": "success",
                "message": "No active projects with Slack channels",
                "projects_processed": 0,
            }

        logger.info(
            f"Found {project_links.count()} active projects with Slack channels"
        )

        total_tasks_created = 0
        total_tasks_updated = 0
        projects_processed = 0
        projects_with_new_messages = 0

        # Process each project
        for project_link in project_links:
            project = project_link.project
            slack_channel = project_link.slack_channel

            try:
                logger.info(f"Processing project: {project.name} (ID: {project.id})")

                # Step 1: Save the old last_message_ts before fetching
                old_last_ts = slack_channel.last_message_ts

                # Step 2: Fetch new messages from Slack API and save to database
                import asyncio

                from integration.services.slack_message_fetcher import (
                    SlackMessageFetcherService,
                )

                try:
                    # Fetch and store messages from Slack
                    # This will update slack_channel.last_message_ts automatically
                    messages_fetched = asyncio.run(
                        SlackMessageFetcherService.fetch_and_store_channel_messages(
                            channel=slack_channel, account=slack_channel.account
                        )
                    )

                    if messages_fetched > 0:
                        logger.info(
                            f"✅ Fetched {messages_fetched} new messages from Slack for project {project.name}"
                        )
                    else:
                        logger.info(
                            f"No new messages from Slack for project {project.name}"
                        )
                        continue

                except Exception as fetch_error:
                    logger.error(
                        f"Failed to fetch Slack messages for project {project.name}: {str(fetch_error)}"
                    )
                    continue
                #
                # Step 3: Reload the channel to get updated last_message_ts
                slack_channel.refresh_from_db()

                # Step 4: Get messages that were just fetched (newer than old timestamp)
                if old_last_ts:
                    # Get messages newer than the old timestamp
                    new_messages = SlackMessage.objects.filter(
                        channel=slack_channel, message_ts__gt=old_last_ts
                    ).order_by("message_ts")
                else:
                    # First time - get recent messages (last 24 hours)
                    from datetime import timedelta

                    yesterday = timezone.now() - timedelta(hours=24)
                    new_messages = SlackMessage.objects.filter(
                        channel=slack_channel, created_at__gte=yesterday
                    ).order_by("message_ts")

                message_count = new_messages.count()

                if message_count == 0:
                    logger.info(f"No messages to analyze for project {project.name}")
                    continue

                projects_with_new_messages += 1
                logger.info(
                    f"📊 Analyzing {message_count} messages for project {project.name}"
                )

                # Format messages for agent
                formatted_messages = []
                for msg in new_messages:
                    formatted_messages.append(
                        {
                            "user": msg.slack_user_name
                            or msg.slack_user_id
                            or "Unknown",
                            "text": msg.message_text or "",
                            "timestamp": msg.message_ts,
                            "thread_ts": msg.thread_ts,
                            "is_thread_reply": bool(
                                msg.thread_ts and msg.thread_ts != msg.message_ts
                            ),
                        }
                    )

                # Get existing tasks for this project
                from project.models import Task

                existing_tasks = Task.objects.filter(project=project).order_by(
                    "-created_at"
                )

                formatted_tasks = []
                for task in existing_tasks:
                    task_data = {
                        "id": task.id,
                        "name": task.name,
                        "description": task.description,
                        "status": task.status,
                        "priority": task.priority,
                        "is_ai_generated": task.is_ai_generated,
                        "depends_on_task_id": task.depends_on.id
                        if task.depends_on
                        else None,
                        "dependent_status": task.dependent_status
                        if task.depends_on
                        else None,
                    }
                    if task.depends_on:
                        depended_task = {
                            "id": task.depends_on.id,
                            "name": task.depends_on.name,
                            "status": task.depends_on.status,
                        }
                        task_data["depends_on_task"] = depended_task

                    if task.parent:
                        parent_task = {
                            "id": task.parent.id,
                            "name": task.parent.name,
                            "status": task.parent.status,
                        }
                        task_data["parent_task"] = parent_task

                    formatted_tasks.append(task_data)

                # Call agent with project-specific data
                agent = SlackProjectTaskAgent()
                result = agent.run(
                    project_id=project.id,
                    project_name=project.name,
                    messages=formatted_messages,
                    existing_tasks=formatted_tasks,
                    slack_channel_name=slack_channel.channel_name,
                )

                if result.get("success"):
                    metrics = result.get("metrics", {})
                    tasks_created = metrics.get("tasks_created", 0)
                    tasks_updated = metrics.get("tasks_updated", 0)

                    total_tasks_created += tasks_created
                    total_tasks_updated += tasks_updated
                    projects_processed += 1

                    logger.info(
                        f"✅ Project {project.name}: "
                        f"{tasks_created} tasks created, {tasks_updated} tasks updated"
                    )

                    # Note: last_message_ts is already updated by fetch_and_store_channel_messages()

                else:
                    logger.error(
                        f"❌ Agent failed for project {project.name}: {result.get('error')}"
                    )

            except Exception as e:
                logger.error(
                    f"Error processing project {project.name}: {str(e)}", exc_info=True
                )
                continue

        # Final summary
        logger.info(
            f"✅ Slack Agent completed: "
            f"{projects_processed}/{project_links.count()} projects processed, "
            f"{projects_with_new_messages} had new messages, "
            f"{total_tasks_created} tasks created, "
            f"{total_tasks_updated} tasks updated"
        )

        return {
            "status": "success",
            "projects_total": project_links.count(),
            "projects_processed": projects_processed,
            "projects_with_new_messages": projects_with_new_messages,
            "total_tasks_created": total_tasks_created,
            "total_tasks_updated": total_tasks_updated,
        }

    except Exception as e:
        logger.error(
            f"❌ Slack Project Task Agent task failed: {str(e)}", exc_info=True
        )

        # Retry on failure
        try:
            self.retry(exc=e)
        except self.MaxRetriesExceededError:
            logger.error("Max retries exceeded for Slack Project Task Agent")
            return {"status": "failed", "error": str(e), "max_retries_exceeded": True}


@shared_task(
    name="ai_agents.generate_product_order_from_project",
    bind=True,
    max_retries=2,
    default_retry_delay=60,  # 1 minute
)
@trace_celery_llm_task("celery_product_order_gen", "product_order_generator")
def generate_product_order_from_project_task(self, project_id: int):
    """
    Celery task to automatically generate products and sales orders from a project.

    This task:
    1. Fetches the project data and related merchandise items
    2. Retrieves AI chatbot conversation history (if project was created via chat)
    3. Analyzes for sellable products using the AI agent
    4. Creates products in inventory (with variants)
    5. Creates a sales order (PENDING status)
    6. Links order items to the order

    The agent receives:
    - Project details (name, code, description, brief, work_type)
    - Merchandise items (if extracted during project creation)
    - Full chat conversation (user and assistant messages only, excluding tool calls)

    This gives the agent complete context to accurately create product orders.

    Args:
        project_id: ID of the project to process

    Returns:
        dict: Task result with order details

    Usage:
        from ai_agents.tasks import generate_product_order_from_project_task
        generate_product_order_from_project_task.delay(project_id=123)
    """
    try:
        logger.info(f"🛍️ Starting product order generation for project {project_id}")

        from ai_agents.agents.product_order_generator import ProductOrderGeneratorAgent
        from project.models import Project

        # Wait longer for database transaction to commit
        time.sleep(10)
        logger.info("⏰ Waited 10 seconds for database transaction to complete")

        # Fetch project
        try:
            project = (
                Project.objects.select_related("work_type", "client")
                .prefetch_related(
                    "merch_items__merch_item", "merch_items__decoration_method"
                )
                .get(id=project_id, is_active=True)
            )
            project.refresh_from_db()
        except Project.DoesNotExist:
            logger.error(f"Project {project_id} not found or inactive")
            return {
                "status": "error",
                "message": f"Project {project_id} not found",
            }

        # Build project data
        project_data = {
            "id": project.id,
            "name": project.name,
            "code": project.code,
            "description": project.description,
            "brief": project.brief,
            "work_type": {
                "id": project.work_type.id if project.work_type else None,
                "name": project.work_type.name if project.work_type else "Unknown",
            },
        }

        # Get client ID
        client_id = project.client_id

        # Build extraction data from merchandise items if available
        extraction_data = {}
        merch_items = project.merch_items.all()
        if merch_items.exists():
            extraction_data["merchandise_items"] = []
            for item in merch_items:
                extraction_data["merchandise_items"].append(
                    {
                        "item_name": item.merch_item.name
                        if item.merch_item
                        else "Unknown",
                        "quantity": None,  # Quantity not stored in ProjectMerchItem
                        "sizes": item.sizes,
                        "brand_preference": item.brand,
                        "decoration_method": item.decoration_method.name
                        if item.decoration_method
                        else None,
                    }
                )

        # Fetch chat messages from AI chatbot sessions (if any)
        chat_messages = []
        try:
            from ai_agents.models import ChatMessage, ChatSession

            # Find sessions linked to this project
            sessions = ChatSession.objects.filter(
                project=project, is_active=True
            ).prefetch_related("messages")

            if sessions.exists():
                logger.info(
                    f"Found {sessions.count()} chat session(s) for project {project.code}"
                )

                # Get all messages from these sessions (only user and assistant, exclude tool/system)
                messages_qs = ChatMessage.objects.filter(
                    session__in=sessions, role__in=["user", "assistant"]
                ).order_by("session__started_at", "sequence_number")

                for msg in messages_qs:
                    chat_messages.append(
                        {
                            "role": msg.role,
                            "content": msg.content,
                            "timestamp": msg.timestamp.isoformat()
                            if msg.timestamp
                            else None,
                        }
                    )

                logger.info(
                    f"Retrieved {len(chat_messages)} chat messages (user/assistant only)"
                )
            else:
                logger.info(f"No chat sessions found for project {project.code}")

        except Exception as e:
            logger.warning(
                f"Could not fetch chat messages for project {project.code}: {str(e)}"
            )
            # Continue without chat messages - not critical for order generation

        # Run agent
        logger.info(f"Running ProductOrderGeneratorAgent for project {project.code}")
        logger.info("📝 Input parameters:")
        logger.info(f"   - project_id: {project_id}")
        logger.info(f"   - client_id: {client_id}")
        logger.info(f"   - chat_messages count: {len(chat_messages)}")
        logger.info(f"   - extraction_data: {extraction_data}")

        agent = ProductOrderGeneratorAgent()
        logger.info(
            f"🤖 Agent initialized: model={agent.model_name}, temp={agent.temperature}"
        )
        logger.info(f"🔧 Tools available: {[tool.name for tool in agent.get_tools()]}")

        result = agent.run(
            project_id=project_id,
            client_id=client_id,
            project_data=project_data,
            extraction_data=extraction_data,
            chat_messages=chat_messages,
        )

        logger.info(f"📊 Agent result: success={result.get('success')}")
        logger.info(
            f"📊 Tool calls made: {result.get('metrics', {}).get('total_tool_calls', 0)}"
        )

        if result.get("success"):
            logger.info(
                f"✅ Product order generation completed for project {project.code}"
            )
            return {
                "status": "success",
                "project_id": project_id,
                "project_code": project.code,
                "result": result,
            }
        else:
            logger.warning(
                f"⚠️ Agent completed but may not have created order: {result.get('output', '')}"
            )
            return {
                "status": "partial",
                "project_id": project_id,
                "project_code": project.code,
                "result": result,
            }

    except Exception as e:
        logger.error(
            f"❌ Product order generation failed for project {project_id}: {str(e)}",
            exc_info=True,
        )

        # Retry on failure
        try:
            self.retry(exc=e)
        except self.MaxRetriesExceededError:
            logger.error(
                f"Max retries exceeded for project order generation (project {project_id})"
            )
            return {
                "status": "failed",
                "project_id": project_id,
                "error": str(e),
                "max_retries_exceeded": True,
            }


@shared_task(name="ai_agents.test_agent")
def test_agent_task():
    """
    Simple test task to verify AI agent setup is working.

    Usage:
        from ai_agents.tasks import test_agent_task
        result = test_agent_task.delay()
    """
    try:
        from django.conf import settings

        from ai_agents.agents.slack_project_task_agent import SlackProjectTaskAgent

        # Check OpenAI API key
        api_key = getattr(settings, "OPENAI_API_KEY", None)
        if not api_key:
            return {
                "status": "error",
                "message": "OPENAI_API_KEY not configured in settings",
            }

        # Try to initialize agent
        agent = SlackProjectTaskAgent()

        return {
            "status": "success",
            "message": "AI agents module is properly configured",
            "agent": agent.agent_name,
            "model": agent.model_name,
        }

    except Exception as e:
        logger.error(f"Agent test failed: {str(e)}")
        return {"status": "error", "message": str(e)}


# =============================================================================
# Bravo Workflow Engine Tasks
# =============================================================================


@shared_task(
    name="ai_agents.cleanup_abandoned_workflow_drafts",
    bind=True,
    max_retries=1,
)
def cleanup_abandoned_workflow_drafts(self):
    """
    Mark expired WorkflowDrafts as abandoned and release their locks.

    Runs daily at 3 AM via Celery beat. Finds drafts where:
    - status is "in_progress"
    - expires_at has passed
    """
    from ai_agents.models import WorkflowDraft
    from ai_agents.workflows.locks import release_workflow_lock

    now = timezone.now()
    expired_drafts = WorkflowDraft.objects.filter(
        status=WorkflowDraft.Status.IN_PROGRESS,
        expires_at__lt=now,
    )

    count = 0
    for draft in expired_drafts:
        # Release any held locks
        if draft.locked_entity_type and draft.locked_entity_id:
            release_workflow_lock(draft.workflow_type, draft.locked_entity_id)

        draft.status = WorkflowDraft.Status.ABANDONED
        draft.abandoned_reason = "timeout"
        draft.save(update_fields=["status", "abandoned_reason", "updated_at"])
        count += 1

    if count > 0:
        logger.info("Cleaned up %d abandoned workflow drafts", count)

    return {"abandoned_count": count}


# =============================================================================
# Badge System Tasks
# =============================================================================


@shared_task(
    name="ai_agents.evaluate_badges_for_object",
    bind=True,
    max_retries=2,
    default_retry_delay=30,
    autoretry_for=(),  # never auto-retry — badge work is best-effort
)
def evaluate_badges_for_object(
    self,
    app_label: str,
    model_name: str,
    pk: int,
    timing: str = "all",
):
    """
    Evaluate badge rules for a single object.

    Dispatched from post_save signals via transaction.on_commit so the
    user's request transaction has already committed by the time we run.
    Errors here CANNOT affect the user's action.

    Args:
        app_label: Django app label, e.g. "project"
        model_name: Lowercased model name, e.g. "task"
        pk: Primary key of the saved instance
        timing: "all" | "real-time" | "periodic" — passed through to the
                engine. Signal handlers pass "real-time"; the daily sweep
                passes "periodic".
    """
    from django.apps import apps

    try:
        model_cls = apps.get_model(app_label, model_name)
    except LookupError:
        logger.warning(
            "evaluate_badges_for_object: unknown model %s.%s",
            app_label,
            model_name,
        )
        return {"status": "skipped", "reason": "unknown_model"}

    try:
        obj = model_cls.objects.get(pk=pk)
    except model_cls.DoesNotExist:
        # Object deleted between save and task pickup — totally fine.
        return {"status": "skipped", "reason": "object_gone"}

    from ai_agents.services.badge_rules import BadgeRulesEngine

    engine = BadgeRulesEngine()
    created, resolved = engine.evaluate_object(obj, timing=timing)
    return {
        "status": "ok",
        "model": f"{app_label}.{model_name}",
        "pk": pk,
        "timing": timing,
        "created": len(created),
        "resolved": len(resolved),
    }


# @shared_task(
#     name="ai_agents.generate_daily_badge_digests",
#     bind=True,
#     max_retries=1,
# )
# def generate_daily_badge_digests(self):
#     """
#     Generate and deliver daily badge digests for all users with open badges.
#
#     Runs every morning at 8 AM via Celery Beat.
#     Groups badges into 3 sections:
#       1. "Needs attention today" — Blocking + time-sensitive Warnings
#       2. "Bravo can resolve" — BravoCanHelp badges with suggested action
#       3. "Low priority" — Info badges
#     Delivers via the existing Notification system (real-time WebSocket).
#     """
#     from django.contrib.auth import get_user_model
#     from django.utils import timezone
#
#     from ai_agents.models import Badge
#     from notification.constants import NotificationTypeChoices
#     from notification.models import Notification
#
#     User = get_user_model()
#     now = timezone.now()
#     snooze_filter = Q(snoozed_until__isnull=True) | Q(snoozed_until__lte=now)
#
#     # Gap 4: include users who are only in routed_to (not the badge owner),
#     # so they also receive the morning digest.
#     users_with_badges = User.objects.filter(
#         Q(owned_badges__resolved_at__isnull=True)
#         | Q(routed_badges__resolved_at__isnull=True),
#         is_active=True,
#     ).distinct()
#
#     delivered = 0
#     for user in users_with_badges:
#         # Badges this user owns or is routed to (excluding snoozed)
#         open_badges = list(
#             Badge.objects.filter(
#                 Q(owner=user) | Q(routed_to=user),
#                 resolved_at__isnull=True,
#             )
#             .filter(snooze_filter)
#             .distinct()
#             .select_related("content_type")
#             .order_by("-badge_type", "-created_at")
#         )
#
#         if not open_badges:
#             continue
#
#         # Also include badges escalated TO this user (snooze filter applies)
#         escalated_to_me = list(
#             Badge.objects.filter(
#                 escalated_to=user,
#                 resolved_at__isnull=True,
#             )
#             .filter(snooze_filter)
#             .exclude(owner=user)
#             .select_related("content_type")
#         )
#
#         needs_attention = [
#             b for b in open_badges if b.badge_type in ("blocking", "warning")
#         ]
#         needs_attention.extend(escalated_to_me)
#         bravo_can_help = [b for b in open_badges if b.badge_type == "bravo"]
#         low_priority = [b for b in open_badges if b.badge_type == "info"]
#
#         # Build digest message
#         lines = ["Good morning! Here's your badge digest:"]
#         if needs_attention:
#             lines.append(f"\nNeeds Attention ({len(needs_attention)}):")
#             for b in needs_attention[:10]:
#                 prefix = "BLOCKING" if b.badge_type == "blocking" else "WARNING"
#                 lines.append(f"  [{prefix}] {b.description}")
#             if len(needs_attention) > 10:
#                 lines.append(f"  ... and {len(needs_attention) - 10} more")
#
#         if bravo_can_help:
#             lines.append(f"\nBravo Can Help ({len(bravo_can_help)}):")
#             for b in bravo_can_help[:5]:
#                 lines.append(f"  {b.description}")
#                 if b.suggested_action:
#                     lines.append(f"    Suggestion: {b.suggested_action}")
#
#         if low_priority:
#             lines.append(f"\nLow Priority ({len(low_priority)}):")
#             for b in low_priority[:5]:
#                 lines.append(f"  {b.description}")
#
#         total = len(needs_attention) + len(bravo_can_help) + len(low_priority)
#         message = "\n".join(lines)
#
#         # Deliver via Notification system
#         try:
#             notification = Notification.objects.create(
#                 title=f"Daily Badge Digest — {total} items need attention",
#                 message=message,
#                 notification_type=NotificationTypeChoices.BADGE_DIGEST,
#             )
#             notification.recipients.add(user)
#             delivered += 1
#         except Exception:
#             logger.exception("Failed to create badge digest for user %s", user.pk)
#
#     logger.info("Badge digests delivered to %d users", delivered)
#     return {"delivered": delivered}


@shared_task(
    name="ai_agents.check_badge_escalations",
    bind=True,
    max_retries=1,
)
def check_badge_escalations(self):
    """
    Check for blocking badges that need escalation.

    Runs every hour via Celery Beat.
    Blocking badges unresolved >48 hours:
      → Escalate to owner's superior (via user.superior FK)
      → Original owner is kept; escalated_to is set
    """
    from ai_agents.models import Badge

    badges_to_check = (
        Badge.objects.filter(
            badge_type="blocking",
            resolved_at__isnull=True,
            escalated=False,
        )
        .select_related("owner", "owner__superior")
        .iterator(chunk_size=200)
    )

    escalated_count = 0
    skipped_no_superior = 0
    for badge in badges_to_check:
        if not badge.needs_escalation:
            continue

        manager = badge.owner.superior if hasattr(badge.owner, "superior") else None
        if manager and manager.is_active:
            badge.escalate(manager)
            escalated_count += 1
        else:
            skipped_no_superior += 1

    logger.info(
        "Badge escalations complete: escalated=%d skipped_no_superior=%d",
        escalated_count,
        skipped_no_superior,
    )
    return {"escalated": escalated_count}


@shared_task(
    name="ai_agents.scan_proposal_aging",
    bind=True,
    max_retries=2,
    default_retry_delay=600,
)
def scan_proposal_aging_task(self):
    """
    Daily sweep of open proposals to fire aging badges (7 / 14 / 21 days).

    Open = status in {sent, re_sent, revision_requested, pending, review}.
    Delegates to BadgeRulesEngine — it auto-resolves badges if the condition
    later clears (e.g. the proposal moves to Won / Lost / Archived).

    Scheduled via CELERY_BEAT_SCHEDULE as `scan-proposal-aging`.
    """
    from ai_agents.services.badge_rules import BadgeRulesEngine
    from project.models import ProjectProposal

    open_statuses = ["sent", "re_sent", "revision_requested", "pending", "review"]
    engine = BadgeRulesEngine()
    evaluated = 0
    created_total = 0
    resolved_total = 0

    qs = ProjectProposal.objects.filter(status__in=open_statuses)
    for proposal in qs.iterator():
        try:
            created, resolved = engine.evaluate_object(proposal)
        except Exception:
            logger.exception("Aging scan failed for proposal pk=%s", proposal.pk)
            continue
        evaluated += 1
        created_total += len(created)
        resolved_total += len(resolved)

    logger.info(
        "Proposal aging scan complete — evaluated=%d, created=%d, resolved=%d",
        evaluated,
        created_total,
        resolved_total,
    )
    return {
        "evaluated": evaluated,
        "badges_created": created_total,
        "badges_resolved": resolved_total,
    }


# Object-type → queryset factory for the periodic sweep. Each entry returns
# the queryset of objects whose periodic rules need re-evaluation.
# Kept here (rather than in badge_rules.py) so the engine layer stays free
# of model imports — circular-import safety.
def _periodic_querysets():
    from billing.models import Bill
    from client.models import ClientProfile, Shipment
    from client.models import Order as ClientOrder
    from inventory.models import Product
    from project.models import Project, ProjectProposal
    from project.models.opportunity import Opportunity
    from project.models.task import Task
    from purchase_order.models import Order as PO
    from purchase_order.models import Vendor
    from quoting.models import Quote
    from social.models import ConceptBatch, ContentItem, Shoot

    return {
        "project": Project.objects.exclude(
            status__in=["completed", "cancelled", "archived"],
        ),
        "task": Task.objects.exclude(
            status__in=["completed", "cancelled", "archived"],
        ),
        # Both PO and CO share model_name "order"; keep them in two
        # separate iterators since the rules use _is_po()/_is_co() to
        # discriminate at evaluation time.
        "order_po": PO.objects.exclude(
            status__in=["delivered", "returned", "cancelled"],
        ),
        "order_co": ClientOrder.objects.exclude(
            status__in=["delivered", "paid", "cancelled"],
        ),
        "bill": Bill.objects.exclude(
            status__in=["paid", "cancelled", "deposited"],
        ),
        "quote": Quote.objects.filter(
            status__in=[
                "draft",
                "pending_review",
                "sent",
                "revision_requested",
                "approved",
            ],
        ),
        "shipment": Shipment.objects.exclude(
            status__in=["delivered", "returned", "cancelled"],
        ),
        "product": Product.objects.filter(alert_on_quantity__isnull=False),
        "vendor": Vendor.objects.all(),
        "clientprofile": ClientProfile.objects.all(),
        "projectproposal": ProjectProposal.objects.filter(
            status__in=["sent", "re_sent", "revision_requested", "pending", "review"],
        ),
        "gmailemail": _email_badge_queryset(),
        # Housekeeping spec additions
        "opportunity": Opportunity.objects.filter(
            status__in=["new", "qualified", "proposal_requested"],
        ),
        "contentitem": ContentItem.objects.exclude(
            status__in=["deployed", "cancelled"],
        ),
        "conceptbatch": ConceptBatch.objects.filter(status="sent"),
        "shoot": Shoot.objects.exclude(status__in=["completed", "cancelled"]),
    }


def _email_badge_queryset():
    from datetime import timedelta

    from django.utils import timezone

    from integration.models.gmail import GmailEmail

    cutoff = timezone.now() - timedelta(hours=72)
    return GmailEmail.objects.filter(
        routing_status__in=["unrouted", "auto_routed"],
        received_at__gte=cutoff,
        is_outbound=False,
    )


@shared_task(
    name="ai_agents.scan_periodic_badges",
    bind=True,
    max_retries=1,
)
def scan_periodic_badges_task(self):
    """
    Daily sweep of all object types with periodic badge rules.

    Replaces / supersedes scan_proposal_aging (which is still scheduled
    for backwards compatibility but is now a subset of this sweep).
    Runs every morning around 7 AM CT via Celery Beat.

    For each open object, runs ONLY the periodic rules — real-time rules
    are handled by post_save signals so we don't double-fire here.

    Each iteration is wrapped in its own try/except — a single bad row
    can never abort the sweep.
    """
    from ai_agents.services.badge_rules import BadgeRulesEngine

    engine = BadgeRulesEngine()
    summary = {}
    total_created = 0
    total_resolved = 0
    total_evaluated = 0

    for obj_type, qs in _periodic_querysets().items():
        evaluated = 0
        created_n = 0
        resolved_n = 0
        for obj in qs.iterator():
            try:
                created, resolved = engine.evaluate_object(
                    obj,
                    timing="periodic",
                )
            except Exception:
                logger.exception(
                    "Periodic badge scan failed for %s pk=%s",
                    obj_type,
                    getattr(obj, "pk", None),
                )
                continue
            evaluated += 1
            created_n += len(created)
            resolved_n += len(resolved)
        summary[obj_type] = {
            "evaluated": evaluated,
            "created": created_n,
            "resolved": resolved_n,
        }
        total_evaluated += evaluated
        total_created += created_n
        total_resolved += resolved_n

    logger.info(
        "Periodic badge sweep complete — evaluated=%d, created=%d, resolved=%d",
        total_evaluated,
        total_created,
        total_resolved,
    )
    return {
        "evaluated": total_evaluated,
        "created": total_created,
        "resolved": total_resolved,
        "by_type": summary,
    }


@shared_task(
    name="ai_agents.scan_monday_morning_badges",
    bind=True,
    max_retries=1,
)
def scan_monday_morning_badges_task(self):
    """
    Weekly sweep of 8 "buried problem" badge rules. Fires every Monday
    at 7:00 AM CT via Celery Beat.

    Evaluates only rules with timing="monday" — these intentionally do NOT
    run in the daily periodic sweep so they surface as fresh Monday signals
    rather than accumulating noise all week.

    Rules covered:
      prj_stale_no_update    — active project silent for 7+ days
      tsk_overdue_no_comment — overdue task with no comment
      content_client_unresponded — content awaiting client review 5+ days
      po_past_lead_time      — SENT PO past vendor lead time
      inv_past_due           — invoice past due, not paid
      content_past_publish_date — content past publish date, not deployed
      shoot_no_crew          — scheduled shoot with no crew
    Note: tsk_forgotten_timer uses timing="periodic" (daily auto-resolve needed).
    """
    from billing.models import Bill
    from project.models import Project
    from project.models.task import Task
    from purchase_order.models import Order as PO
    from social.models import ContentItem, Shoot

    from ai_agents.services.badge_rules import BadgeRulesEngine

    engine = BadgeRulesEngine()
    total_created = 0
    total_resolved = 0

    qs_map = {
        "project": Project.objects.exclude(
            status__in=["completed", "cancelled", "archived"]
        ),
        "task": Task.objects.exclude(
            status__in=["completed", "cancelled", "archived"]
        ),
        # Only SENT POs are relevant for the lead-time rule; narrow the scan.
        "order_po": PO.objects.filter(status="sent"),
        "bill": Bill.objects.exclude(
            status__in=["paid", "cancelled", "deposited"]
        ),
        "contentitem": ContentItem.objects.exclude(
            status__in=["deployed", "cancelled"]
        ),
        "shoot": Shoot.objects.filter(status="scheduled"),
    }

    for obj_type, qs in qs_map.items():
        for obj in qs.iterator():
            try:
                created, resolved = engine.evaluate_object(obj, timing="monday")
                total_created += len(created)
                total_resolved += len(resolved)
            except Exception:
                logger.exception(
                    "Monday badge scan failed for %s pk=%s",
                    obj_type,
                    getattr(obj, "pk", None),
                )

    logger.info(
        "Monday morning badge scan complete — created=%d resolved=%d",
        total_created,
        total_resolved,
    )
    return {"created": total_created, "resolved": total_resolved}


@shared_task(
    name="ai_agents.scan_email_badges",
    bind=True,
    max_retries=1,
)
def scan_email_badges_task(self):
    """
    Hourly sweep for email-specific badges (unrouted, digest failed).

    Runs more frequently than the daily sweep because emails need faster
    attention — PMs should see unrouted badges within ~1 hour.
    """
    from ai_agents.services.badge_rules import BadgeRulesEngine

    engine = BadgeRulesEngine()
    qs = _email_badge_queryset()
    created_n = 0
    resolved_n = 0
    evaluated = 0

    for email in qs.iterator():
        try:
            created, resolved = engine.evaluate_object(email, timing="periodic")
        except Exception:
            logger.exception(
                "Email badge scan failed for GmailEmail pk=%s",
                email.pk,
            )
            continue
        evaluated += 1
        created_n += len(created)
        resolved_n += len(resolved)

    logger.info(
        "Email badge sweep — evaluated=%d, created=%d, resolved=%d",
        evaluated,
        created_n,
        resolved_n,
    )
    return {"evaluated": evaluated, "created": created_n, "resolved": resolved_n}


# =============================================================================
# Audit System Tasks
# =============================================================================


@shared_task(
    name="ai_agents.run_audit_scan",
    bind=True,
    max_retries=1,
)
def run_audit_scan_task(self, domain=None, incremental=False, scan_record_ids=None):
    """
    On-demand or weekly audit scan task.

    Runs all (or a single) domain's audit rules and creates badges for
    detected anomalies. If domain is None, runs all 6 domains sequentially.

    domain: one of tasks_and_time, projects, invoices_and_billing, orders_and_pos,
            clients, vendors, or None for all
    incremental: if True, only scans objects updated since the last completed scan
    scan_record_ids: list of pre-created AuditScanRecord pk values. When domain
            is a single key, this should be a single-element list.
    """
    from ai_agents.services.audit_rules import (
        AuditRulesEngine,
        detect_timer_overlaps,
        get_all_domains,
    )

    engine = AuditRulesEngine()

    if domain is not None:
        domains_to_scan = [domain]
    else:
        domains_to_scan = get_all_domains()

    results = {}
    total_created = 0
    total_skipped = 0

    for idx, d in enumerate(domains_to_scan):
        # Resolve the pre-created record for this domain
        record_id = None
        if scan_record_ids and idx < len(scan_record_ids):
            record_id = scan_record_ids[idx]

        try:
            result = engine.run_domain_scan(
                d,
                incremental=incremental,
                scan_record_id=record_id,
            )
            results[d] = result
            total_created += result.get("created", 0)
            total_skipped += result.get("skipped", 0)
            logger.info(
                "Audit scan domain=%s status=%s created=%d skipped=%d",
                d,
                result.get("status"),
                result.get("created"),
                result.get("skipped"),
            )
        except Exception:
            logger.exception("Audit scan failed for domain=%s", d)
            results[d] = {"domain": d, "status": "failed"}
            if record_id:
                _mark_scan_failed(record_id, d)

    # Cross-task rule: timer overlap detection
    if domain is None or domain == "tasks_and_time":
        try:
            overlap_results = detect_timer_overlaps()
            logger.info("Timer overlap detection found %d groups", len(overlap_results))
            if "tasks_and_time" in results:
                results["tasks_and_time"]["overlaps"] = len(overlap_results)
        except Exception:
            logger.exception("Timer overlap detection failed")

    _send_audit_slack_notification(results, total_created, total_skipped)

    return {
        "domains_scanned": domains_to_scan,
        "total_created": total_created,
        "total_skipped": total_skipped,
        "results": results,
    }


def _mark_scan_failed(scan_record_id, domain):
    from django.utils import timezone

    from ai_agents.models import AuditScanRecord

    AuditScanRecord.objects.filter(pk=scan_record_id).update(
        status="failed",
        error_message=f"Scan failed for domain {domain}",
        completed_at=timezone.now(),
    )


def _send_audit_slack_notification(results, total_created, total_skipped):
    """Send a Slack notification with audit scan results."""
    from integration.models import SlackAccount, SlackChannel
    from integration.services.slack import SlackService

    if total_created == 0:
        text = "Weekly audit scan complete. No new issues found."
    else:
        breakdown = []
        from ai_agents.services.audit_rules import get_domain_label

        for domain, result in sorted(results.items()):
            if isinstance(result, dict):
                created = result.get("created", 0)
                skipped = result.get("skipped", 0)
                if created > 0:
                    label = get_domain_label(domain)
                    breakdown.append(
                        f"  {label}: {created} new (skipped {skipped} verified)"
                    )
        summary = "\n".join(breakdown)
        text = (
            f"Weekly audit scan complete. {total_created} new issues found:\n"
            f"{summary}\n"
            f"{total_skipped} previously-verified items were skipped."
        )

    try:
        channel_name = getattr(
            __import__("django.conf", fromlist=["settings"]).settings,
            "AUDIT_SLACK_CHANNEL",
            "general",
        )
        account = SlackAccount.objects.filter(is_active=True).first()
        if account is None:
            logger.error("Audit Slack notification: no active SlackAccount found")
            return

        channel = SlackChannel.objects.filter(
            account=account,
            name__iexact=channel_name,
        ).first()
        if channel is None:
            channel = SlackChannel.objects.filter(
                account=account,
                name__icontains=channel_name,
            ).first()
        if channel is None:
            logger.error(
                "Audit Slack notification: channel '%s' not found for account %s",
                channel_name,
                account.workspace_name,
            )
            return

        service = SlackService(account)
        resp = service.send_message(channel_id=channel.channel_id, text=text)
        if not resp.get("ok"):
            logger.error("Audit Slack notification failed: %s", resp.get("error"))
        else:
            logger.info("Audit Slack notification sent to %s", channel_name)
    except Exception as e:
        logger.error("Failed to send audit Slack notification: %s", e)


@shared_task(
    name="ai_agents.check_audit_escalations",
    bind=True,
    max_retries=1,
)
def check_audit_escalations_task(self):
    """
    Audit-specific escalation check — runs every hour.

    For audit badges (rule_key starts with audit_):
    - Day 10 (240 hours): escalate unresolved badges from owner to Bose
    - Day 20 (480 hours): if still unresolved after Bose escalation, re-flag
      for Bose's MANUAL decision (not auto-escalated to Andy)
    """
    from datetime import timedelta

    from django.conf import settings
    from django.contrib.auth import get_user_model

    from ai_agents.models import Badge

    User = get_user_model()
    triage_email = getattr(settings, "AUDIT_TRIAGE_USER_EMAIL", "")
    if not triage_email:
        logger.warning(
            "AUDIT_TRIAGE_USER_EMAIL not set — skipping audit escalation check"
        )
        return {"escalated": 0}

    try:
        triage_user = User.objects.get(email=triage_email, is_active=True)
    except User.DoesNotExist:
        logger.warning("AUDIT_TRIAGE_USER_EMAIL=%s not found/inactive", triage_email)
        return {"escalated": 0}

    now = timezone.now()
    day_10_threshold = now - timedelta(hours=240)
    day_20_threshold = now - timedelta(hours=480)

    escalated_day10 = 0
    escalated_day20 = 0

    # Day 10: escalate to Bose (first escalation)
    for badge in (
        Badge.objects.filter(
            rule_key__startswith="audit_",
            resolved_at__isnull=True,
            escalated=False,
            created_at__lte=day_10_threshold,
        )
        .select_related("owner")
        .iterator()
    ):
        badge.escalate(triage_user)
        badge.resolution_data = {"escalation_round": 1, "escalated_at_day": 10}
        badge.save(update_fields=["resolution_data"])
        escalated_day10 += 1
        logger.info("Audit badge %s escalated to triage (Day 10)", badge.pk)

    # Day 20: re-escalate to Bose for manual decision
    # Only applies to badges already escalated and still unresolved 10+ days
    # after first escalation (i.e., 20+ days since creation)
    for badge in (
        Badge.objects.filter(
            rule_key__startswith="audit_",
            resolved_at__isnull=True,
            escalated=True,
            escalated_at__lte=day_10_threshold,  # escalated 10+ days ago
            created_at__lte=day_20_threshold,
        )
        .select_related("owner")
        .iterator()
    ):
        if badge.escalated_to_id == triage_user.pk:
            existing_data = badge.resolution_data or {}
            if existing_data.get("escalation_round") == 1:
                badge.resolution_data = {
                    "escalation_round": 2,
                    "needs_bose_decision": True,
                }
                badge.save(update_fields=["resolution_data"])
                escalated_day20 += 1
                logger.info(
                    "Audit badge %s flagged for Day 20 Bose decision (owner=%s)",
                    badge.pk,
                    badge.owner.email if badge.owner else None,
                )

    if escalated_day10 or escalated_day20:
        logger.info(
            "Audit escalation: %d Day-10, %d Day-20",
            escalated_day10,
            escalated_day20,
        )

    return {"escalated_day10": escalated_day10, "escalated_day20": escalated_day20}


@shared_task(
    name="ai_agents.detect_audit_patterns",
    bind=True,
    max_retries=1,
)
def detect_audit_patterns_task(self):
    """
    Pattern detection: check for users with 10+ unresolved audit badges
    and zero resolutions in the last 7 days.

    Creates pattern badges routed to the triage user.

    Scheduled weekly via Celery beat or triggered after audit scans.
    """
    from datetime import timedelta

    from django.conf import settings
    from django.contrib.auth import get_user_model
    from django.contrib.contenttypes.models import ContentType
    from django.db.models import Count

    from ai_agents.models import Badge

    User = get_user_model()
    triage_email = getattr(settings, "AUDIT_TRIAGE_USER_EMAIL", "")
    if not triage_email:
        logger.warning("AUDIT_TRIAGE_USER_EMAIL not set — skipping pattern detection")
        return {"patterns_found": 0}

    try:
        triage_user = User.objects.get(email=triage_email, is_active=True)
    except User.DoesNotExist:
        return {"patterns_found": 0}

    threshold = getattr(settings, "AUDIT_PATTERN_THRESHOLD", 10)
    pattern_days = getattr(settings, "AUDIT_PATTERN_DAYS", 7)
    cutoff = timezone.now() - timedelta(days=pattern_days)

    # Exclude Bose from pattern detection (she's the auditor, not the auditee)
    unresolved = (
        Badge.objects.filter(
            rule_key__startswith="audit_",
            resolved_at__isnull=True,
        )
        .exclude(owner_id=triage_user.pk)
        .values("owner_id")
        .annotate(
            cnt=Count("id"),
        )
        .filter(cnt__gte=threshold)
    )

    patterns_created = 0
    for row in unresolved:
        user_id = row["owner_id"]
        cnt = row["cnt"]

        # Check zero progress in last N days
        has_recent_resolution = Badge.objects.filter(
            rule_key__startswith="audit_",
            owner_id=user_id,
            resolved_at__gte=cutoff,
        ).exists()
        if has_recent_resolution:
            continue

        try:
            user = User.objects.get(pk=user_id, is_active=True)
        except User.DoesNotExist:
            continue

        user_ct = ContentType.objects.get_for_model(User)

        if not Badge.objects.filter(
            content_type=user_ct,
            object_id=user.pk,
            rule_key="audit_pattern_stagnation",
            resolved_at__isnull=True,
        ).exists():
            badge = Badge(
                badge_type="warning",
                content_type=user_ct,
                object_id=user.pk,
                description=(
                    f"{user.name} has {cnt} unresolved audit issues "
                    f"and hasn't addressed any in the past {pattern_days} days."
                ),
                rule_key="audit_pattern_stagnation",
                owner=triage_user,
            )
            badge.save()
            badge.routed_to.set([triage_user])
            patterns_created += 1
            logger.info(
                "Audit pattern badge created for user=%s (%d unresolved, zero progress)",
                user.email,
                cnt,
            )

    return {"patterns_created": patterns_created}


# @shared_task(
#     name="ai_agents.create_thursday_time_review_badges",
#     bind=True,
#     max_retries=2,
#     default_retry_delay=300,
# )
# def create_thursday_time_review_badges_task(self):
#     """Badge-2: create weekly time review badges every Thursday at 3 PM CT."""
#     from ai_agents.services.time_review import create_thursday_time_review_badges
#
#     result = create_thursday_time_review_badges()
#     logger.info(
#         "Thursday time review badges — created=%s skipped=%s",
#         result["created"],
#         result["skipped"],
#     )
#     return result


@shared_task(
    name="ai_agents.auto_resolve_friday_time_review_badges",
    bind=True,
    max_retries=2,
    default_retry_delay=300,
)
def auto_resolve_friday_time_review_badges_task(self):
    """Badge-2: auto-resolve open weekly time review badges Friday at 5 PM CT."""
    from ai_agents.services.time_review import auto_resolve_friday_time_review_badges

    result = auto_resolve_friday_time_review_badges()
    logger.info(
        "Friday time review auto-resolve — resolved=%s",
        result["resolved"],
    )
    return result


@shared_task(
    name="ai_agents.run_time_email_mismatch_scan",
    bind=True,
    max_retries=2,
    default_retry_delay=300,
)
def run_time_email_mismatch_scan_task(self):
    """Badge-1: Friday 3 PM CT scan for time logged without client communications."""
    from ai_agents.services.time_email_mismatch import (
        run_weekly_time_email_mismatch_scan,
    )

    result = run_weekly_time_email_mismatch_scan()
    logger.info(
        "Time/email mismatch scan — created=%s skipped=%s resolved=%s",
        result["created"],
        result["skipped"],
        result["resolved"],
    )
    return result


@shared_task(
    name="ai_agents.run_warehouse_burnout_scan",
    bind=True,
    max_retries=2,
    default_retry_delay=300,
)
def run_warehouse_burnout_scan_task(self):
    """Badge-3: Daily 6 PM CT warehouse burnout and inactivity scan."""
    from ai_agents.services.burnout_detection import run_daily_warehouse_burnout_scan

    result = run_daily_warehouse_burnout_scan()
    logger.info(
        "Warehouse burnout scan — burnout=%s inactivity=%s auto_resolved=%s",
        result["burnout_created"],
        result["inactivity_created"],
        result["auto_resolved"],
    )
    return result
