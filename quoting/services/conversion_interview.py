"""
Conversion interview service — gate convert_to_order until Jana answers Q&A.
"""

from __future__ import annotations

from django.db import transaction
from django.utils import timezone

from quoting.conversion_schema import build_conversion_questions
from quoting.models import (
    ConversionInterview,
    ConversionInterviewStatusChoices,
    ProposalStatusChoices,
)


def needs_conversion_qa(proposal) -> bool:
    """True when approve should pause for Jana's conversion answers."""
    if proposal.quote_id is None:
        return False

    existing = ConversionInterview.objects.filter(proposal=proposal).first()
    if existing is not None and existing.is_completed:
        return False

    questions = build_conversion_questions(proposal.quote)
    return bool(questions)


def start_conversion_interview(proposal) -> ConversionInterview:
    """
    Create (or return) a pending ConversionInterview after client approval.
    Does not run convert_to_order.
    """
    quote = proposal.quote
    questions = build_conversion_questions(quote)

    interview, _created = ConversionInterview.objects.get_or_create(
        proposal=proposal,
        defaults={
            "quote": quote,
            "status": ConversionInterviewStatusChoices.PENDING,
            "questions_snapshot": questions,
            "answers": {},
        },
    )
    if interview.quote_id is None and quote is not None:
        interview.quote = quote
        interview.save(update_fields=["quote", "updated_at"])
    if not interview.questions_snapshot:
        interview.questions_snapshot = questions
        interview.save(update_fields=["questions_snapshot", "updated_at"])
    return interview


def get_conversion_questions(proposal) -> dict:
    interview = ConversionInterview.objects.filter(proposal=proposal).first()
    if interview and interview.questions_snapshot:
        questions = interview.questions_snapshot
    elif proposal.quote_id:
        questions = build_conversion_questions(proposal.quote)
    else:
        questions = []
    return {
        "proposal_id": proposal.pk,
        "status": interview.status if interview else "not_started",
        "questions": questions,
        "answers": interview.answers if interview else {},
    }


def _validate_answers(questions: list, answers: dict) -> dict:
    """Return cleaned answers or raise ValueError."""
    cleaned: dict = {}
    question_map = {q["key"]: q for q in questions}

    for key, question in question_map.items():
        value = answers.get(key)
        required = question.get("required", True)

        if key == "is_rush":
            if value is None and required:
                raise ValueError("is_rush is required")
            if value is not None and not isinstance(value, bool):
                # Accept "true"/"false" strings from form clients
                if isinstance(value, str) and value.lower() in ("true", "false"):
                    value = value.lower() == "true"
                else:
                    raise ValueError("is_rush must be a boolean")
            cleaned[key] = bool(value) if value is not None else False
            continue

        if key == "ship_to":
            if (value is None or value == "") and required:
                raise ValueError("ship_to is required")
            if value is not None and value != "":
                try:
                    cleaned[key] = int(value)
                except (TypeError, ValueError) as exc:
                    raise ValueError("ship_to must be an address id") from exc
            continue

        if key == "vendor_instructions":
            text = (value or "").strip() if isinstance(value, str) else ""
            if required and not text:
                raise ValueError("vendor_instructions is required")
            cleaned[key] = text
            continue

        if required and (value is None or value == ""):
            raise ValueError(f"{key} is required")
        cleaned[key] = value

    return cleaned


def apply_conversion_answers(quote, answers: dict) -> None:
    """Write Q&A answers onto the quote before convert_to_order."""
    update_fields: list[str] = []

    ship_to_id = answers.get("ship_to")
    if ship_to_id:
        from user.models import Address

        address = Address.objects.filter(pk=ship_to_id, user_id=quote.client_id).first()
        if not address:
            raise ValueError("ship_to address not found for this client")
        quote.ship_to_address = address
        update_fields.append("ship_to_address")

    instructions = (answers.get("vendor_instructions") or "").strip()
    if instructions:
        prefix = "Vendor instructions (conversion Q&A):\n"
        if prefix.strip() not in (quote.notes or ""):
            quote.notes = (
                f"{quote.notes.rstrip()}\n\n{prefix}{instructions}".strip()
                if quote.notes
                else f"{prefix}{instructions}"
            )
            update_fields.append("notes")

    if update_fields:
        update_fields.append("updated_at")
        quote.save(update_fields=update_fields)


@transaction.atomic
def submit_conversion_answers(proposal, answers: dict, *, user=None) -> dict:
    """
    Jana submits conversion Q&A → apply context → fan-out convert.
    """
    if proposal.status not in (
        ProposalStatusChoices.APPROVED,
        ProposalStatusChoices.CONVERTED,
    ):
        raise ValueError(
            f"Conversion Q&A can only be submitted for approved proposals "
            f"(current status: {proposal.status})."
        )

    if proposal.quote_id is None:
        raise ValueError("Proposal has no linked quote.")

    if proposal.status == ProposalStatusChoices.CONVERTED:
        return {
            "success": True,
            "already_converted": True,
            "proposal_id": proposal.pk,
        }

    interview = ConversionInterview.objects.filter(proposal=proposal).first()
    if interview is None:
        interview = start_conversion_interview(proposal)
    if interview.is_completed:
        # Answers already in — run fan-out if somehow stuck approved
        from quoting.services.fanout import ProposalApprovalFanOut

        fan_result = ProposalApprovalFanOut.execute(proposal)
        return {"success": fan_result.get("success", False), **fan_result}

    questions = interview.questions_snapshot or build_conversion_questions(proposal.quote)
    cleaned = _validate_answers(questions, answers or {})

    apply_conversion_answers(proposal.quote, cleaned)

    interview.answers = cleaned
    interview.status = ConversionInterviewStatusChoices.COMPLETED
    interview.completed_by = user
    interview.completed_at = timezone.now()
    interview.save(
        update_fields=[
            "answers",
            "status",
            "completed_by",
            "completed_at",
            "updated_at",
        ]
    )

    from quoting.services.badges import resolve_conversion_qa_badge
    from quoting.services.fanout import ProposalApprovalFanOut

    resolve_conversion_qa_badge(proposal)
    fan_result = ProposalApprovalFanOut.execute(proposal)
    proposal.refresh_from_db()

    return {
        "success": fan_result.get("success", False),
        "proposal_id": proposal.pk,
        "status": proposal.status,
        "answers": cleaned,
        "order_id": fan_result.get("order_id"),
        "purchase_order_count": fan_result.get("purchase_order_count", 0),
        "error": fan_result.get("error"),
    }
