import logging
from dataclasses import dataclass

from langchain_core.messages import SystemMessage, HumanMessage
from pydantic import BaseModel, Field

# get_llm is imported lazily inside digest() to break a circular import:
# integration.services → ai_agents.agents → ai_agents.tools → integration.services

logger = logging.getLogger(__name__)

ACTION_TYPE_CHOICES = (
    "task_created",
    "task_updated",
    "order_created",
    "informational",
    "no_action",
)


class EmailDigestOutput(BaseModel):
    """Structured output schema for the email digest LLM call."""

    ai_summary: str = Field(
        description=(
            "2-3 sentence summary of the email written for a project manager. "
            "Focus on what the sender wants and any deadlines mentioned."
        )
    )
    action_type: str = Field(
        description=(
            "Classify the email intent. One of: "
            "task_created (new work request), "
            "task_updated (change to existing work), "
            "order_created (purchase/order intent), "
            "informational (FYI/status update/acknowledgment), "
            "no_action (thank-you/auto-reply/irrelevant)"
        )
    )
    related_task_ids: list[int] = Field(
        default_factory=list,
        description=(
            "IDs of existing tasks this email relates to. "
            "Empty list if no existing tasks are relevant."
        ),
    )


@dataclass
class DigestResult:
    ai_summary: str
    action_type: str
    related_task_ids: list[int]


_DIGEST_SYSTEM_PROMPT = """\
You are an email classifier and summarizer for a project management platform.

Given an email and project context, produce:
1. A 2-3 sentence summary for the project manager (concise, actionable, no jargon)
2. A classification of what action this email requires
3. IDs of existing tasks this email relates to (if any)

Classification rules:
- task_created: sender is requesting NEW work not covered by existing tasks
- task_updated: sender is changing, updating, or adding to EXISTING work
- order_created: sender is placing an order, confirming a purchase, or requesting pricing
- informational: status update, FYI, acknowledgment, general info sharing
- no_action: thank-you note, auto-reply, newsletter, or irrelevant content

When in doubt between task_created and task_updated, check the existing tasks list. \
If an existing task covers this topic, classify as task_updated. \
If no existing task covers it, classify as task_created.

Only include task IDs from the provided existing tasks list. Do not invent IDs."""


class EmailDigestService:
    """Classifies and summarizes routed emails using a lightweight LLM call."""

    @classmethod
    def digest(
        cls,
        *,
        subject: str,
        body: str,
        sender: str,
        project_name: str,
        project_type: str,
        existing_tasks: list[dict],
    ) -> DigestResult:
        truncated_body = body[:3000] if body else ""

        tasks_text = "\n".join(
            f"- [ID:{t['id']}] {t['name']} (status: {t['status']})"
            for t in existing_tasks
        ) or "(no existing tasks)"

        user_message = (
            f"PROJECT: {project_name} ({project_type})\n\n"
            f"EXISTING TASKS:\n{tasks_text}\n\n"
            f"EMAIL:\nFrom: {sender}\nSubject: {subject}\n\n{truncated_body}"
        )

        from ai_agents.agents.base import get_llm  # lazy import — avoids circular dep
        llm = get_llm(fast=True, max_tokens=500)
        structured_llm = llm.with_structured_output(EmailDigestOutput)

        try:
            result: EmailDigestOutput = structured_llm.invoke([
                SystemMessage(content=_DIGEST_SYSTEM_PROMPT),
                HumanMessage(content=user_message),
            ])
        except Exception:
            logger.exception("EmailDigestService LLM call failed for '%s'", subject)
            return DigestResult(
                ai_summary="",
                action_type="no_action",
                related_task_ids=[],
            )

        action_type = result.action_type if result.action_type in ACTION_TYPE_CHOICES else "no_action"

        valid_ids = {t["id"] for t in existing_tasks}
        related_ids = [tid for tid in result.related_task_ids if tid in valid_ids]

        return DigestResult(
            ai_summary=result.ai_summary,
            action_type=action_type,
            related_task_ids=related_ids,
        )
