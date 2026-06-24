"""
Celery tasks for AI agent execution.

These tasks handle scheduled and on-demand execution of AI agents.
"""
import logging
import time

from celery import shared_task
from django.utils import timezone
from django.db.models import Q

logger = logging.getLogger(__name__)


@shared_task(
    name='ai_agents.run_slack_project_task_agent',
    bind=True,
    max_retries=3,
    default_retry_delay=300  # 5 minutes
)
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

        from project.models import Project
        from integration.models.slack import ProjectSlackChannel, SlackMessage
        from ai_agents.agents.slack_project_task_agent import SlackProjectTaskAgent

        # Get all active projects with Slack channel connections
        project_links = ProjectSlackChannel.objects.filter(
            ~Q(project__status__in=['pending', 'completed', 'cancelled', 'archived']),
            slack_channel__is_monitoring=True,
            slack_channel__is_active=True,
        ).select_related('project', 'slack_channel', 'slack_channel__account')

        if not project_links.exists():
            logger.info("No active projects with Slack channels found")
            return {
                "status": "success",
                "message": "No active projects with Slack channels",
                "projects_processed": 0
            }

        logger.info(f"Found {project_links.count()} active projects with Slack channels")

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
                from integration.services.slack_message_fetcher import SlackMessageFetcherService
                import asyncio

                try:
                    # Fetch and store messages from Slack
                    # This will update slack_channel.last_message_ts automatically
                    messages_fetched = asyncio.run(
                        SlackMessageFetcherService.fetch_and_store_channel_messages(
                            channel=slack_channel,
                            account=slack_channel.account
                        )
                    )

                    if messages_fetched > 0:
                        logger.info(f"✅ Fetched {messages_fetched} new messages from Slack for project {project.name}")
                    else:
                        logger.info(f"No new messages from Slack for project {project.name}")
                        continue

                except Exception as fetch_error:
                    logger.error(f"Failed to fetch Slack messages for project {project.name}: {str(fetch_error)}")
                    continue
        #
                # Step 3: Reload the channel to get updated last_message_ts
                slack_channel.refresh_from_db()

                # Step 4: Get messages that were just fetched (newer than old timestamp)
                if old_last_ts:
                    # Get messages newer than the old timestamp
                    new_messages = SlackMessage.objects.filter(
                        channel=slack_channel,
                        message_ts__gt=old_last_ts
                    ).order_by('message_ts')
                else:
                    # First time - get recent messages (last 24 hours)
                    from datetime import timedelta
                    yesterday = timezone.now() - timedelta(hours=24)
                    new_messages = SlackMessage.objects.filter(
                        channel=slack_channel,
                        created_at__gte=yesterday
                    ).order_by('message_ts')

                message_count = new_messages.count()

                if message_count == 0:
                    logger.info(f"No messages to analyze for project {project.name}")
                    continue

                projects_with_new_messages += 1
                logger.info(f"📊 Analyzing {message_count} messages for project {project.name}")

                # Format messages for agent
                formatted_messages = []
                for msg in new_messages:
                    formatted_messages.append({
                        'user': msg.slack_user_name or msg.slack_user_id or 'Unknown',
                        'text': msg.message_text or '',
                        'timestamp': msg.message_ts,
                        'thread_ts': msg.thread_ts,
                        'is_thread_reply': bool(msg.thread_ts and msg.thread_ts != msg.message_ts),
                    })

                # Get existing tasks for this project
                from project.models import Task
                existing_tasks = Task.objects.filter(
                    project=project
                ).order_by('-created_at')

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
                    if task.depends_on:
                        depended_task = {
                            "id": task.depends_on.id,
                            "name": task.depends_on.name,
                            "status": task.depends_on.status,
                        }
                        task_data['depends_on_task'] = depended_task

                    if task.parent:
                        parent_task = {
                            "id": task.parent.id,
                            "name": task.parent.name,
                            "status": task.parent.status,
                        }
                        task_data['parent_task'] = parent_task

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

                if result.get('success'):
                    metrics = result.get('metrics', {})
                    tasks_created = metrics.get('tasks_created', 0)
                    tasks_updated = metrics.get('tasks_updated', 0)

                    total_tasks_created += tasks_created
                    total_tasks_updated += tasks_updated
                    projects_processed += 1

                    logger.info(
                        f"✅ Project {project.name}: "
                        f"{tasks_created} tasks created, {tasks_updated} tasks updated"
                    )

                    # Note: last_message_ts is already updated by fetch_and_store_channel_messages()

                else:
                    logger.error(f"❌ Agent failed for project {project.name}: {result.get('error')}")

            except Exception as e:
                logger.error(f"Error processing project {project.name}: {str(e)}", exc_info=True)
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
        logger.error(f"❌ Slack Project Task Agent task failed: {str(e)}", exc_info=True)

        # Retry on failure
        try:
            self.retry(exc=e)
        except self.MaxRetriesExceededError:
            logger.error("Max retries exceeded for Slack Project Task Agent")
            return {
                "status": "failed",
                "error": str(e),
                "max_retries_exceeded": True
            }


@shared_task(
    name='ai_agents.generate_product_order_from_project',
    bind=True,
    max_retries=2,
    default_retry_delay=60  # 1 minute
)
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

        from project.models import Project
        from ai_agents.agents.product_order_generator import ProductOrderGeneratorAgent

        # Wait longer for database transaction to commit
        time.sleep(10)
        logger.info(f"⏰ Waited 10 seconds for database transaction to complete")


        # Fetch project
        try:
            project = Project.objects.select_related(
                'work_type',
                'client'
            ).prefetch_related(
                'merch_items__merch_item',
                'merch_items__decoration_method'
            ).get(
                id=project_id,
                is_active=True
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
            'id': project.id,
            'name': project.name,
            'code': project.code,
            'description': project.description,
            'brief': project.brief,
            'work_type': {
                'id': project.work_type.id if project.work_type else None,
                'name': project.work_type.name if project.work_type else 'Unknown',
            }
        }

        # Get client ID
        client_id = project.client_id

        # Build extraction data from merchandise items if available
        extraction_data = {}
        merch_items = project.merch_items.all()
        if merch_items.exists():
            extraction_data['merchandise_items'] = []
            for item in merch_items:
                extraction_data['merchandise_items'].append({
                    'item_name': item.merch_item.name if item.merch_item else 'Unknown',
                    'quantity': None,  # Quantity not stored in ProjectMerchItem
                    'sizes': item.sizes,
                    'brand_preference': item.brand,
                    'decoration_method': item.decoration_method.name if item.decoration_method else None,
                })

        # Fetch chat messages from AI chatbot sessions (if any)
        chat_messages = []
        try:
            from ai_agents.models import ChatSession, ChatMessage

            # Find sessions linked to this project
            sessions = ChatSession.objects.filter(
                project=project,
                is_active=True
            ).prefetch_related('messages')

            if sessions.exists():
                logger.info(f"Found {sessions.count()} chat session(s) for project {project.code}")

                # Get all messages from these sessions (only user and assistant, exclude tool/system)
                messages_qs = ChatMessage.objects.filter(
                    session__in=sessions,
                    role__in=['user', 'assistant']
                ).order_by('session__started_at', 'sequence_number')

                for msg in messages_qs:
                    chat_messages.append({
                        'role': msg.role,
                        'content': msg.content,
                        'timestamp': msg.timestamp.isoformat() if msg.timestamp else None,
                    })

                logger.info(f"Retrieved {len(chat_messages)} chat messages (user/assistant only)")
            else:
                logger.info(f"No chat sessions found for project {project.code}")

        except Exception as e:
            logger.warning(f"Could not fetch chat messages for project {project.code}: {str(e)}")
            # Continue without chat messages - not critical for order generation

        # Run agent
        logger.info(f"Running ProductOrderGeneratorAgent for project {project.code}")
        logger.info(f"📝 Input parameters:")
        logger.info(f"   - project_id: {project_id}")
        logger.info(f"   - client_id: {client_id}")
        logger.info(f"   - chat_messages count: {len(chat_messages)}")
        logger.info(f"   - extraction_data: {extraction_data}")

        agent = ProductOrderGeneratorAgent()
        logger.info(f"🤖 Agent initialized: model={agent.model_name}, temp={agent.temperature}")
        logger.info(f"🔧 Tools available: {[tool.name for tool in agent.get_tools()]}")

        result = agent.run(
            project_id=project_id,
            client_id=client_id,
            project_data=project_data,
            extraction_data=extraction_data,
            chat_messages=chat_messages,
        )

        logger.info(f"📊 Agent result: success={result.get('success')}")
        logger.info(f"📊 Tool calls made: {result.get('metrics', {}).get('total_tool_calls', 0)}")

        if result.get('success'):
            logger.info(f"✅ Product order generation completed for project {project.code}")
            return {
                "status": "success",
                "project_id": project_id,
                "project_code": project.code,
                "result": result,
            }
        else:
            logger.warning(f"⚠️ Agent completed but may not have created order: {result.get('output', '')}")
            return {
                "status": "partial",
                "project_id": project_id,
                "project_code": project.code,
                "result": result,
            }

    except Exception as e:
        logger.error(f"❌ Product order generation failed for project {project_id}: {str(e)}", exc_info=True)

        # Retry on failure
        try:
            self.retry(exc=e)
        except self.MaxRetriesExceededError:
            logger.error(f"Max retries exceeded for project order generation (project {project_id})")
            return {
                "status": "failed",
                "project_id": project_id,
                "error": str(e),
                "max_retries_exceeded": True
            }


@shared_task(name='ai_agents.test_agent')
def test_agent_task():
    """
    Simple test task to verify AI agent setup is working.

    Usage:
        from ai_agents.tasks import test_agent_task
        result = test_agent_task.delay()
    """
    try:
        from ai_agents.agents.slack_project_task_agent import SlackProjectTaskAgent
        from django.conf import settings

        # Check OpenAI API key
        api_key = getattr(settings, 'OPENAI_API_KEY', None)
        if not api_key:
            return {
                "status": "error",
                "message": "OPENAI_API_KEY not configured in settings"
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
        return {
            "status": "error",
            "message": str(e)
        }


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
            app_label, model_name,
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


@shared_task(
    name="ai_agents.generate_daily_badge_digests",
    bind=True,
    max_retries=1,
)
def generate_daily_badge_digests(self):
    """
    Generate and deliver daily badge digests for all users with open badges.

    Runs every morning at 8 AM via Celery Beat.
    Groups badges into 3 sections:
      1. "Needs attention today" — Blocking + time-sensitive Warnings
      2. "Bravo can resolve" — BravoCanHelp badges with suggested action
      3. "Low priority" — Info badges
    Delivers via the existing Notification system (real-time WebSocket).
    """
    from django.contrib.auth import get_user_model
    from django.utils import timezone
    from ai_agents.models import Badge
    from notification.constants import NotificationTypeChoices
    from notification.models import Notification

    User = get_user_model()
    now = timezone.now()
    snooze_filter = Q(snoozed_until__isnull=True) | Q(snoozed_until__lte=now)

    # Gap 4: include users who are only in routed_to (not the badge owner),
    # so they also receive the morning digest.
    users_with_badges = User.objects.filter(
        Q(owned_badges__resolved_at__isnull=True) |
        Q(routed_badges__resolved_at__isnull=True),
        is_active=True,
    ).distinct()

    delivered = 0
    for user in users_with_badges:
        # Badges this user owns or is routed to (excluding snoozed)
        open_badges = list(Badge.objects.filter(
            Q(owner=user) | Q(routed_to=user),
            resolved_at__isnull=True,
        ).filter(snooze_filter).distinct().select_related("content_type").order_by(
            "-badge_type", "-created_at"
        ))

        if not open_badges:
            continue

        # Also include badges escalated TO this user (snooze filter applies)
        escalated_to_me = list(Badge.objects.filter(
            escalated_to=user,
            resolved_at__isnull=True,
        ).filter(snooze_filter).exclude(owner=user).select_related("content_type"))

        needs_attention = [b for b in open_badges if b.badge_type in ("blocking", "warning")]
        needs_attention.extend(escalated_to_me)
        bravo_can_help = [b for b in open_badges if b.badge_type == "bravo"]
        low_priority = [b for b in open_badges if b.badge_type == "info"]

        # Build digest message
        lines = [f"Good morning! Here's your badge digest:"]
        if needs_attention:
            lines.append(f"\nNeeds Attention ({len(needs_attention)}):")
            for b in needs_attention[:10]:
                prefix = "BLOCKING" if b.badge_type == "blocking" else "WARNING"
                lines.append(f"  [{prefix}] {b.description}")
            if len(needs_attention) > 10:
                lines.append(f"  ... and {len(needs_attention) - 10} more")

        if bravo_can_help:
            lines.append(f"\nBravo Can Help ({len(bravo_can_help)}):")
            for b in bravo_can_help[:5]:
                lines.append(f"  {b.description}")
                if b.suggested_action:
                    lines.append(f"    Suggestion: {b.suggested_action}")

        if low_priority:
            lines.append(f"\nLow Priority ({len(low_priority)}):")
            for b in low_priority[:5]:
                lines.append(f"  {b.description}")

        total = len(needs_attention) + len(bravo_can_help) + len(low_priority)
        message = "\n".join(lines)

        # Deliver via Notification system
        try:
            notification = Notification.objects.create(
                title=f"Daily Badge Digest — {total} items need attention",
                message=message,
                notification_type=NotificationTypeChoices.BADGE_DIGEST,
            )
            notification.recipients.add(user)
            delivered += 1
        except Exception:
            logger.exception("Failed to create badge digest for user %s", user.pk)

    logger.info("Badge digests delivered to %d users", delivered)
    return {"delivered": delivered}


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

    badges_to_check = Badge.objects.filter(
        badge_type="blocking",
        resolved_at__isnull=True,
        escalated=False,
    ).select_related("owner", "owner__superior")

    escalated_count = 0
    for badge in badges_to_check:
        if not badge.needs_escalation:
            continue

        manager = badge.owner.superior if hasattr(badge.owner, "superior") else None
        if manager and manager.is_active:
            badge.escalate(manager)
            escalated_count += 1
            logger.info(
                "Badge %s escalated from %s to %s",
                badge.pk, badge.owner, manager,
            )
        else:
            logger.warning(
                "Badge %s needs escalation but owner %s has no active superior",
                badge.pk, badge.owner,
            )

    if escalated_count > 0:
        logger.info("Escalated %d blocking badges", escalated_count)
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
        evaluated, created_total, resolved_total,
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
    from client.models import ClientProfile, Order as ClientOrder, Shipment
    from inventory.models import Product
    from project.models import Project, ProjectProposal
    from project.models.opportunity import Opportunity
    from project.models.task import Task
    from purchase_order.models import Order as PO, Vendor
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
            status__in=["delivered", "paid", "cancelled", "returned"],
        ),
        "bill": Bill.objects.exclude(
            status__in=["paid", "cancelled", "deposited"],
        ),
        "quote": Quote.objects.filter(
            status__in=[
                "draft", "pending_review", "sent",
                "revision_requested", "approved",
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
    from integration.models.gmail import GmailEmail
    from django.utils import timezone
    from datetime import timedelta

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
                    obj, timing="periodic",
                )
            except Exception:
                logger.exception(
                    "Periodic badge scan failed for %s pk=%s",
                    obj_type, getattr(obj, "pk", None),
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
        total_evaluated, total_created, total_resolved,
    )
    return {
        "evaluated": total_evaluated,
        "created": total_created,
        "resolved": total_resolved,
        "by_type": summary,
    }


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
                "Email badge scan failed for GmailEmail pk=%s", email.pk,
            )
            continue
        evaluated += 1
        created_n += len(created)
        resolved_n += len(resolved)

    logger.info(
        "Email badge sweep — evaluated=%d, created=%d, resolved=%d",
        evaluated, created_n, resolved_n,
    )
    return {"evaluated": evaluated, "created": created_n, "resolved": resolved_n}
