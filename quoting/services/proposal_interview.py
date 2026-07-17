"""
Proposal interview service — validation, section generation, proposal creation.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from django.db import transaction

from quoting.interview_schema import (
    map_engagement_to_project_type,
    validate_answers,
)
from quoting.models import (
    Proposal,
    ProposalInterview,
    ProposalStatusChoices,
    ProposalTemplate,
    Quote,
)

logger = logging.getLogger(__name__)


def derive_primary_type(answers: dict[str, Any]) -> str:
    types = answers.get("engagement_types") or []
    if isinstance(types, list) and types:
        return str(types[0])
    return ""


def build_tone_from_answers(answers: dict[str, Any]) -> str:
    parts: list[str] = []
    familiarity = answers.get("familiarity")
    decision_style = answers.get("decision_style")
    ambition = answers.get("ambition_vs_stability")
    design_grade = answers.get("design_grade")
    client_relationship = answers.get("client_relationship")

    if familiarity == "cold":
        parts.append("High proof density — include case studies and credentials.")
    elif familiarity in ("hot", "embedded"):
        parts.append("Zero proof density — client already knows LFB's work.")

    if decision_style == "data_driven":
        parts.append("Emphasize ROI, metrics, and benchmarks.")
    elif decision_style == "vision_driven":
        parts.append("Emphasize aspiration, imagination, and future state.")
    elif decision_style == "pragmatic":
        parts.append("Be direct and efficient — no fluff.")
    elif decision_style == "relationship_driven":
        parts.append("Use warm 'we' language and shared history.")

    if ambition == "ambition":
        parts.append("Forward-looking, growth-oriented voice.")
    elif ambition == "stability":
        parts.append("Reliable, consistent, steady voice.")

    if design_grade == "signature":
        parts.append("Elevated, portfolio-caliber creative language.")
    elif design_grade == "essential":
        parts.append("Efficient, budget-conscious language.")

    if client_relationship == "new":
        parts.append("Earn trust — demonstrate LFB paid attention.")
    elif client_relationship == "existing":
        parts.append("Continuity and partnership — reference shared history.")

    return " ".join(parts)


def build_interview_context_text(interview: ProposalInterview) -> str:
    """Build a rich text block from interview answers for the LLM."""
    answers = interview.answers or {}
    lines = [
        f"Proposal title: {interview.title or 'Untitled'}",
        f"Primary engagement type: {interview.primary_type or 'other'}",
        f"Engagement types: {', '.join(answers.get('engagement_types') or [])}",
        f"Client relationship: {answers.get('client_relationship', '')}",
        f"Verticals: {', '.join(answers.get('verticals') or [])}",
        f"Discovery phase: {answers.get('discovery', '')}",
        f"Design grade: {answers.get('design_grade', '')}",
        f"Catalyst: {answers.get('catalyst', '')}",
    ]
    if answers.get("referrer_name"):
        lines.append(f"Referrer: {answers['referrer_name']}")
    lines.extend([
        "",
        f"Client problem / opportunity:\n{answers.get('client_problem', '')}",
        "",
        f"LFB point of view:\n{answers.get('lfb_pov', '')}",
        "",
        f"Deliverables:\n{_format_deliverables(answers.get('deliverables'))}",
        "",
        f"Timeline:\n{_format_timeline(answers.get('timeline'))}",
        "",
        f"Billing model: {answers.get('billing_model', '')}",
        "",
        f"Exclusions: {answers.get('custom_exclusions') or 'None'}",
    ])
    lines.extend([
        "",
        f"Client familiarity with LFB: {answers.get('familiarity', '')}",
        f"Decision style: {answers.get('decision_style', '')}",
        f"Ambition vs stability: {answers.get('ambition_vs_stability', '')}",
    ])
    return "\n".join(lines)


def _format_deliverables(deliverables: Any) -> str:
    if not deliverables:
        return "Not specified"
    if not isinstance(deliverables, list):
        return str(deliverables)
    parts = []
    for item in deliverables:
        if isinstance(item, dict):
            if item.get("type") == "merch":
                parts.append(
                    f"- {item.get('quantity', '?')}× merch item #{item.get('merch_item_id', '?')} "
                    f"({item.get('decoration', '')}, {item.get('colors', '')})"
                )
            else:
                parts.append(f"- {item.get('name', 'Item')}: {item.get('description', '')}")
        else:
            parts.append(f"- {item}")
    return "\n".join(parts) or "Not specified"


def _format_timeline(timeline: Any) -> str:
    if not timeline or not isinstance(timeline, dict):
        return "Flexible — to be confirmed at kickoff"
    parts = []
    if timeline.get("start_date"):
        parts.append(f"Start: {timeline['start_date']}")
    if timeline.get("target_end_date"):
        parts.append(f"Target end: {timeline['target_end_date']}")
    deadline = timeline.get("hard_deadline")
    if isinstance(deadline, dict) and deadline.get("date"):
        name = deadline.get("name", "Event")
        parts.append(f"Hard deadline: {name} on {deadline['date']}")
    return "\n".join(parts) or "Flexible — to be confirmed at kickoff"


def _resolve_client_name(interview: ProposalInterview) -> str:
    if interview.client:
        return interview.client.name or interview.client.email.split("@")[0].title()
    return "Valued Client"


def _resolve_contact_name(interview: ProposalInterview) -> str:
    name = _resolve_client_name(interview)
    return name.split()[0] if name else "there"


def generate_sections_for_interview(interview: ProposalInterview) -> dict[str, Any]:
    """
    Generate 7 proposal sections from interview answers.
    Uses quote-backed generation when a quote is linked; otherwise standalone LLM.
    """
    validation = validate_answers(interview.answers or {})
    if not validation["valid"]:
        return {
            "error": "Interview is incomplete",
            "validation": validation,
        }

    answers = interview.answers or {}
    project_type = map_engagement_to_project_type(interview.primary_type)
    tone = build_tone_from_answers(answers)
    interview_context = build_interview_context_text(interview)

    if interview.quote_id:
        from ai_agents.tools.proposal_creation_tools import GenerateProposalSectionsTool

        tool = GenerateProposalSectionsTool()
        result = tool._run(
            quote_id=interview.quote_id,
            client_name=_resolve_client_name(interview),
            client_contact_name=_resolve_contact_name(interview),
            project_type=project_type,
            project_description=answers.get("client_problem"),
            why_now=answers.get("lfb_pov"),
            tone=tone,
            interview_context=interview_context,
        )
    else:
        result = _generate_standalone_sections(
            interview=interview,
            project_type=project_type,
            tone=tone,
            interview_context=interview_context,
        )

    if result.get("error"):
        return result

    sections = {
        k: v
        for k, v in result.items()
        if k
        in (
            "personal_letter",
            "context",
            "point_of_view",
            "approach",
            "scope_of_work",
            "timeline",
            "terms",
        )
    }
    interview.generated_sections = sections
    interview.save(update_fields=["generated_sections", "updated_at"])

    return {
        "interview_id": interview.id,
        "primary_type": interview.primary_type,
        "sections": sections,
        "section_previews": result.get("section_previews", {}),
        "total_chars": result.get("total_chars", sum(len(v) for v in sections.values())),
    }


def _generate_standalone_sections(
    *,
    interview: ProposalInterview,
    project_type: str,
    tone: str,
    interview_context: str,
) -> dict[str, Any]:
    """LLM generation for interviews without a linked quote."""
    from langchain_core.messages import HumanMessage, SystemMessage
    from langchain_openai import ChatOpenAI

    from ai_agents.services.proposal_skills import compose_rules_prompt

    client_name = _resolve_client_name(interview)
    contact_name = _resolve_contact_name(interview)
    rules_prompt = compose_rules_prompt(project_type=project_type)

    system_parts = [
        "You are a senior proposal writer for LFB (Loaded For Bear), a creative agency "
        "in Memphis, TN. Write long-form, high-quality proposals that read like a narrative. "
        "Michael Carpenter is the founder.",
        f"\nInterview answers:\n{interview_context}",
    ]
    if rules_prompt:
        system_parts.append(rules_prompt)
    if tone:
        system_parts.append(f"Tone guidance: {tone}")
    system_parts.append(
        "\nOutput ONLY valid JSON with keys: personal_letter, context, point_of_view, "
        "approach, scope_of_work, timeline, terms. Plain text with \\n\\n between paragraphs."
    )
    system = "\n\n".join(system_parts)

    prompt = (
        f"Write a complete proposal for {client_name} (contact: {contact_name}).\n"
        f"Project type: {project_type}.\n"
        "Use the interview answers above. Each section must be substantive (3-5 paragraphs "
        "except timeline). Include exclusions in scope_of_work. For retainer engagements, "
        "state clearly that unused hours do NOT roll over."
    )

    llm = ChatOpenAI(model="gpt-4o", temperature=0.5, max_tokens=8000)
    response = llm.invoke([SystemMessage(content=system), HumanMessage(content=prompt)])
    raw = response.content.strip()

    if raw.startswith("```"):
        raw = raw.split("```")[1]
        if raw.startswith("json"):
            raw = raw[4:]
    raw = raw.strip().rstrip("```").strip()

    expected_keys = [
        "personal_letter", "context", "point_of_view",
        "approach", "scope_of_work", "timeline", "terms",
    ]

    try:
        sections = json.loads(raw)
    except Exception as exc:
        logger.warning("Standalone section JSON parse failed: %s", exc)
        sections = {k: "" for k in expected_keys}

    for key in expected_keys:
        sections.setdefault(key, "")

    section_previews = {k: (v[:200] + "…" if len(v) > 200 else v) for k, v in sections.items()}

    return {
        "sections_generated": list(sections.keys()),
        "section_previews": section_previews,
        "total_chars": sum(len(v) for v in sections.values()),
        **sections,
    }


def pick_template_for_interview(interview: ProposalInterview) -> ProposalTemplate | None:
    """Pick a ProposalTemplate based on interview primary type or linked quote."""
    from quoting.services.proposal_builder import pick_template_for_quote

    if interview.quote_id:
        try:
            quote = Quote.objects.prefetch_related("line_items", "service_lines").get(
                id=interview.quote_id
            )
            return pick_template_for_quote(quote)
        except Quote.DoesNotExist:
            pass

    primary = interview.primary_type or "other"
    template_type = "merchandise" if primary == "merchandise" else "service"
    tmpl = (
        ProposalTemplate.objects.filter(template_type=template_type)
        .order_by("-created_at")
        .first()
    )
    return tmpl or ProposalTemplate.objects.order_by("-created_at").first()


def _format_valid_until(*, quote: Quote | None = None) -> str:
    if quote and quote.expiry_date:
        return quote.expiry_date.strftime("%B %d, %Y")
    return "TBD"


def create_proposal_from_interview(
    interview: ProposalInterview,
    *,
    template_id: int | None = None,
    sections: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Create a quoting.Proposal from a completed interview."""
    validation = validate_answers(interview.answers or {})
    if not validation["valid"]:
        return {"error": "Interview is incomplete", "validation": validation}

    if interview.proposal_id:
        proposal = interview.proposal
        return {
            "already_exists": True,
            "interview_id": interview.id,
            "proposal": proposal,
        }

    if interview.quote_id:
        try:
            quote = Quote.objects.select_related("proposal").get(id=interview.quote_id)
            if hasattr(quote, "proposal") and quote.proposal is not None:
                interview.proposal = quote.proposal
                interview.save(update_fields=["proposal", "updated_at"])
                return {
                    "already_exists": True,
                    "interview_id": interview.id,
                    "proposal": quote.proposal,
                }
        except Quote.DoesNotExist:
            return {"error": f"Quote {interview.quote_id} not found"}

    resolved_sections = sections or interview.generated_sections
    if not resolved_sections:
        gen_result = generate_sections_for_interview(interview)
        if gen_result.get("error"):
            return gen_result
        resolved_sections = gen_result.get("sections", {})

    from quoting.services.proposal_builder import (
        build_line_items_html,
        build_service_lines_html,
        determine_investment_section_type,
        inject_grapes_content,
        inject_html_content,
    )

    if template_id:
        tmpl = ProposalTemplate.objects.filter(id=template_id).first()
        if not tmpl:
            return {"error": f"ProposalTemplate {template_id} not found"}
    else:
        tmpl = pick_template_for_interview(interview)
        if not tmpl:
            return {"error": "No ProposalTemplate found. Run seed_proposal_templates."}

    client = interview.client
    client_email = client.email if client else ""
    client_name = _resolve_client_name(interview)

    quote = None
    if interview.quote_id:
        quote = Quote.objects.select_related("prepared_by").prefetch_related(
            "line_items", "service_lines"
        ).get(id=interview.quote_id)

    valid_until = _format_valid_until(quote=quote)

    if quote:
        investment_type = determine_investment_section_type(quote)
        prepared_by_name = quote.prepared_by.name if quote.prepared_by else "LFB Creative"
        tokens = {
            "title": interview.title or quote.title or f"{client_name} — Proposal",
            "investment_section_type": investment_type,
            "show_quote_table": "true" if investment_type in ("merchandise", "mixed") else "false",
            "client_name": client_name,
            "client_email": client_email,
            "prepared_by": prepared_by_name,
            "quote_code": quote.code or "",
            "valid_until": valid_until,
            "subtotal": _fmt_currency(quote.subtotal),
            "tax": _fmt_currency(getattr(quote, "tax_amount", None)),
            "total": _fmt_currency(quote.total),
            "line_items_html": build_line_items_html(quote),
            "service_lines_html": build_service_lines_html(quote),
        }
    else:
        tokens = {
            "title": interview.title or f"{client_name} — Proposal",
            "investment_section_type": "service",
            "show_quote_table": "false",
            "client_name": client_name,
            "client_email": client_email,
            "prepared_by": "LFB Creative",
            "quote_code": "",
            "valid_until": valid_until,
            "subtotal": "$0.00",
            "tax": "$0.00",
            "total": "TBD",
            "line_items_html": "",
            "service_lines_html": "",
        }

    section_defaults = {
        "personal_letter": f"Dear {client_name},\n\nThank you for the opportunity to work together.\n\nBest,\nMichael",
        "context": "Based on our conversations, the timing is right to invest in this work.",
        "point_of_view": "The typical approach falls short — we build lasting infrastructure instead.",
        "approach": "We align on direction, execute in phases, and deliver with your approval at each gate.",
        "scope_of_work": "Deliverables are outlined in this proposal. Exclusions are listed explicitly.",
        "timeline": "Timeline to be confirmed at kickoff.",
        "terms": "Payment terms and assumptions will be confirmed before work begins.",
    }
    for key, default in section_defaults.items():
        tokens[key] = resolved_sections.get(key, default)
        if key == "personal_letter":
            tokens["intro_letter"] = tokens[key]
        if key == "context":
            tokens["opportunity_summary"] = tokens[key]

    populated_json = inject_grapes_content(tmpl.json_design or {}, tokens)
    populated_html = inject_html_content(tmpl.html_design or "", tokens)

    with transaction.atomic():
        proposal = Proposal.objects.create(
            quote=quote,
            client=client,
            title=interview.title or tokens["title"],
            client_email=client_email,
            html_design=populated_html,
            json_design=populated_json,
            status=ProposalStatusChoices.DRAFT,
        )
        interview.proposal = proposal
        interview.save(update_fields=["proposal", "updated_at"])

    return {
        "interview_id": interview.id,
        "proposal": proposal,
    }


def _fmt_currency(value) -> str:
    from decimal import Decimal

    if value is None:
        return "$0.00"
    try:
        return f"${Decimal(str(value)):,.2f}"
    except Exception:
        return str(value)


def resolve_client_for_interview(
    *,
    quote_id: int | None = None,
    client_id: int | None = None,
    client_email: str = "",
    client_name: str = "",
):
    """Resolve or create the client user for a proposal interview."""
    from django.shortcuts import get_object_or_404

    from user.constants import UserRoleChoices
    from user.models import User

    email = (client_email or "").strip().lower()
    name = (client_name or "").strip()

    if quote_id:
        quote = get_object_or_404(Quote.objects.select_related("client"), id=quote_id)
        if ProposalInterview.objects.filter(quote_id=quote_id).exists():
            raise ValueError("This quote already has a proposal interview.")
        if not quote.client:
            raise ValueError("Quote has no client — assign a client before starting an interview.")
        return quote.client

    if client_id:
        return get_object_or_404(
            User.objects.filter(role=UserRoleChoices.CLIENT),
            id=client_id,
        )

    existing = User.objects.filter(role=UserRoleChoices.CLIENT, email__iexact=email).first()
    if existing:
        return existing

    if not email:
        raise ValueError("client_email is required when client_id is not provided.")

    display_name = name or email.split("@")[0].replace(".", " ").title()
    base_username = email.split("@")[0].replace(".", "_")[:140]
    username = base_username
    counter = 1
    while User.objects.filter(username=username).exists():
        username = f"{base_username}_{counter}"
        counter += 1
    return User.objects.create(
        email=email,
        name=display_name,
        username=username,
        role=UserRoleChoices.CLIENT,
        is_active=True,
    )


def resolve_quote_for_interview(quote_id: int | None) -> Quote | None:
    if not quote_id:
        return None
    from django.shortcuts import get_object_or_404

    quote = get_object_or_404(Quote, id=quote_id)
    if ProposalInterview.objects.filter(quote=quote).exists():
        raise ValueError("This quote already has a proposal interview.")
    return quote


def submit_proposal_interview(
    *,
    client,
    quote: Quote | None,
    title: str,
    answers: dict[str, Any],
    template_id: int | None = None,
) -> dict[str, Any]:
    """
    One-shot: validate all answers, create interview, generate sections, create Proposal.
    No layers, draft, or resume required.
    """
    validation = validate_answers(answers)
    if not validation["valid"]:
        return {"error": "Interview is incomplete", "validation": validation}

    with transaction.atomic():
        interview = ProposalInterview.objects.create(
            quote=quote,
            client=client,
            title=title or "",
            answers=answers,
            primary_type=derive_primary_type(answers),
        )

    return create_proposal_from_interview(
        interview,
        template_id=template_id,
    )
