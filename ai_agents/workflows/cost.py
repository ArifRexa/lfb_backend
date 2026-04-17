"""
Cost Tracking & Limits — enforce per-session and per-user LLM call budgets.

Called before every LLM step to check if limits have been reached.
After every LLM call, update BravoAuditEvent cost fields.
"""

import logging
from datetime import timedelta

from django.conf import settings
from django.db.models import Sum
from django.utils import timezone

from ai_agents.models import BravoAuditEvent

logger = logging.getLogger(__name__)


class CostLimitExceeded(Exception):
    """Raised when an LLM cost limit is reached."""

    def __init__(self, limit_type: str, current: int, limit: int):
        self.limit_type = limit_type
        self.current = current
        self.limit = limit
        super().__init__(
            f"LLM call limit reached ({limit_type}): {current}/{limit}. "
            f"Please simplify your request or try again later."
        )


def get_cost_limits() -> dict:
    """Get cost limits from settings with defaults."""
    return getattr(settings, "BRAVO_COST_LIMITS", {
        "max_llm_calls_per_session": 50,
        "max_llm_calls_per_user_per_day": 500,
        "max_llm_calls_per_workflow": 20,
    })


def check_cost_limits(session_id: int, user_id: int, workflow_type: str | None = None):
    """
    Check if any cost limits have been exceeded.

    Raises CostLimitExceeded if a limit is reached.
    """
    limits = get_cost_limits()

    # Per-session limit
    session_calls = BravoAuditEvent.objects.filter(
        session_id=session_id,
    ).aggregate(total=Sum("llm_calls_count"))["total"] or 0

    max_session = limits.get("max_llm_calls_per_session", 50)
    if session_calls >= max_session:
        raise CostLimitExceeded("session", session_calls, max_session)

    # Per-user daily limit
    today_start = timezone.now().replace(hour=0, minute=0, second=0, microsecond=0)
    user_daily_calls = BravoAuditEvent.objects.filter(
        session__user_id=user_id,
        created_at__gte=today_start,
    ).aggregate(total=Sum("llm_calls_count"))["total"] or 0

    max_daily = limits.get("max_llm_calls_per_user_per_day", 500)
    if user_daily_calls >= max_daily:
        raise CostLimitExceeded("daily_user", user_daily_calls, max_daily)

    # Per-workflow limit
    if workflow_type:
        workflow_calls = BravoAuditEvent.objects.filter(
            session_id=session_id,
            workflow_type=workflow_type,
        ).aggregate(total=Sum("llm_calls_count"))["total"] or 0

        max_workflow = limits.get("max_llm_calls_per_workflow", 20)
        if workflow_calls >= max_workflow:
            raise CostLimitExceeded("workflow", workflow_calls, max_workflow)


def record_llm_usage(
    session_id: int,
    workflow_type: str = "",
    input_tokens: int = 0,
    output_tokens: int = 0,
    model: str = "gpt-4o-mini",
):
    """
    Record LLM usage after a call completes.

    Creates or updates a BravoAuditEvent with cost information.
    """
    # Approximate cost per token (GPT-4o-mini pricing as of 2024)
    _COST_PER_INPUT_TOKEN = 0.00000015   # $0.15 / 1M tokens
    _COST_PER_OUTPUT_TOKEN = 0.0000006   # $0.60 / 1M tokens

    estimated_cost = (
        input_tokens * _COST_PER_INPUT_TOKEN
        + output_tokens * _COST_PER_OUTPUT_TOKEN
    )

    BravoAuditEvent.objects.create(
        session_id=session_id,
        event_type="llm_call",
        workflow_type=workflow_type,
        llm_calls_count=1,
        llm_tokens_input=input_tokens,
        llm_tokens_output=output_tokens,
        estimated_cost_usd=estimated_cost,
        outputs={"model": model},
    )
