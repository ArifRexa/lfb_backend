"""
Celery tasks for AI agent execution.

These tasks handle scheduled and on-demand execution of AI agents.
"""
import logging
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
