"""
Throttle A9 — conversational opportunity intake readiness and follow-up questions.

Assumption (spec does not define exact questions): we require client_id, title,
and three intake_answers keys before create — new vs existing client, timeline,
and scope size.
"""

from __future__ import annotations

from typing import Any

REQUIRED_INTAKE_ANSWER_KEYS = (
    "client_relationship",  # new vs existing
    "timeline",  # rush vs standard / target timing
    "scope_size",  # rough size of work
)

FOLLOW_UP_QUESTIONS: dict[str, str] = {
    "client_relationship": "Is this a new client or an existing Scout client?",
    "timeline": "Is this a rush timeline or standard schedule? Any hard deadline?",
    "scope_size": "Rough scope size (e.g. single deliverable, full campaign, ongoing retainer)?",
}


def assess_conversational_intake(payload: dict[str, Any]) -> dict[str, Any]:
    """
    Return readiness for CreateOpportunityFromConversationTool.

    When not ready, includes 2–3 follow_up_questions for Bravo to ask the user.
    """
    missing_questions: list[dict[str, str]] = []

    client_id = payload.get("client_id")
    if not client_id:
        missing_questions.append(
            {
                "key": "client_id",
                "question": "Which client is this for? Search clients and confirm the client_id.",
            }
        )

    title = (payload.get("title") or "").strip()
    if not title:
        missing_questions.append(
            {
                "key": "title",
                "question": "What should we call this opportunity (short title)?",
            }
        )

    answers = payload.get("intake_answers") or {}
    for key in REQUIRED_INTAKE_ANSWER_KEYS:
        if not str(answers.get(key) or "").strip():
            missing_questions.append(
                {"key": key, "question": FOLLOW_UP_QUESTIONS[key]}
            )

    # Spec: 2–3 follow-ups — cap at three for the agent turn
    follow_up = missing_questions[:3]
    ready = len(follow_up) == 0

    return {
        "ready": ready,
        "status": "ready" if ready else "needs_followup",
        "follow_up_questions": follow_up,
        "missing_count": len(missing_questions),
    }
