"""
Deterministic handlers for the send_slack workflow.

Delegates actual Slack delivery to the existing SendSlackMessageTool
so we don't duplicate API/channel logic.
"""

import logging

logger = logging.getLogger(__name__)


def resolve_slack_target(workflow_state: dict) -> dict:
    """
    Determine the target channel from collected entities.

    Accepts:
    - project_id → looks up linked Slack channel
    - channel_id → uses directly
    - workspace + channel_name → resolves by name

    Sets draft_payload["channel_resolved"] and a human-readable target label.
    """
    entities = workflow_state.get("collected_entities", {})
    project_id = entities.get("project_id")
    channel_id = entities.get("channel_id")
    channel_name = entities.get("channel_name", "")

    resolved = {}

    if project_id:
        try:
            from project.models import ProjectSlackChannel  # noqa
            link = ProjectSlackChannel.objects.select_related("slack_channel").get(
                project_id=project_id
            )
            resolved = {
                "channel_id": link.slack_channel.id,
                "channel_label": f"#{link.slack_channel.name} (project {project_id})",
                "channel_resolved": True,
            }
        except Exception:
            resolved = {
                "channel_resolved": False,
                "error": f"No Slack channel linked to project {project_id}.",
            }
    elif channel_id:
        resolved = {
            "channel_id": channel_id,
            "channel_label": f"channel #{channel_id}",
            "channel_resolved": True,
        }
    elif channel_name:
        resolved = {
            "channel_label": channel_name,
            "channel_resolved": False,
            "error": f"Channel lookup by name '{channel_name}' not yet supported — provide channel_id or project_id.",
        }
    else:
        resolved = {
            "channel_resolved": False,
            "error": "No target specified — need project_id or channel_id.",
        }

    return {
        **workflow_state,
        "draft_payload": {
            **workflow_state.get("draft_payload", {}),
            **resolved,
        },
    }


def execute_send_slack(workflow_state: dict) -> dict:
    """
    Deliver the Slack message via the existing SendSlackMessageTool.
    """
    from ai_agents.tools.slack_tools import SendSlackMessageTool

    entities = workflow_state.get("collected_entities", {})
    draft = workflow_state.get("draft_payload", {})

    channel_id = draft.get("channel_id") or entities.get("channel_id")
    project_id = entities.get("project_id")
    message = entities.get("message", "")
    thread_ts = entities.get("thread_ts")

    if not message:
        return {
            **workflow_state,
            "execution_result": {"success": False, "error": "No message text provided."},
        }

    tool = SendSlackMessageTool()
    result = tool._run(
        message=message,
        channel_id=channel_id,
        project_id=project_id,
        thread_ts=thread_ts,
    )

    return {
        **workflow_state,
        "execution_result": result,
    }
