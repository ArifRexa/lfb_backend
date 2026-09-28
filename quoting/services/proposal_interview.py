"""
Proposal interview service — validation, section generation, proposal creation.
"""

from __future__ import annotations

import logging
from decimal import Decimal
from typing import Any, Optional

from django.db import transaction

from app.utils import format_money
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
from quoting.services.billing_terms import build_terms_body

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


SECTION_KEYS = (
    "personal_letter",
    "context",
    "point_of_view",
    "approach",
    "scope_of_work",
    "timeline",
    "terms",
)

SECTION_ORDER = list(SECTION_KEYS)


def _timeline_content_from_answers(timeline: Any) -> dict[str, Any]:
    intro = _format_timeline(timeline)
    phases: list[dict[str, str]] = []
    if isinstance(timeline, dict):
        if timeline.get("start_date"):
            phases.append({
                "name": "Kickoff",
                "range": str(timeline["start_date"]),
                "description": "Project start and planning alignment.",
            })
        if timeline.get("target_end_date"):
            phases.append({
                "name": "Target Delivery",
                "range": str(timeline["target_end_date"]),
                "description": "Planned completion window.",
            })
        deadline = timeline.get("hard_deadline")
        if isinstance(deadline, dict) and deadline.get("date"):
            phases.append({
                "name": str(deadline.get("name") or "Hard Deadline"),
                "range": str(deadline["date"]),
                "description": "Final hard deadline.",
            })
    return {"intro": intro, "phases": phases}


def _section_body_text(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if value is None:
        return ""
    return str(value).strip()


def _section_content_to_text(key: str, content: Any) -> str:
    if key == "scope_of_work" and isinstance(content, dict):
        included = _section_body_text(content.get("included"))
        excluded = _section_body_text(content.get("excluded"))
        parts = []
        if included:
            parts.append(f"Included:\n{included}")
        if excluded:
            parts.append(f"Excluded:\n{excluded}")
        return "\n\n".join(parts)
    if key == "timeline" and isinstance(content, dict):
        intro = _section_body_text(content.get("intro"))
        phases = content.get("phases") or []
        phase_lines = []
        if isinstance(phases, list):
            for phase in phases:
                if not isinstance(phase, dict):
                    continue
                name = _section_body_text(phase.get("name")) or "Phase"
                phase_range = _section_body_text(phase.get("range"))
                description = _section_body_text(phase.get("description"))
                line = name
                if phase_range:
                    line += f" ({phase_range})"
                if description:
                    line += f" - {description}"
                phase_lines.append(line)
        parts = []
        if intro:
            parts.append(intro)
        if phase_lines:
            parts.append("\n".join(phase_lines))
        return "\n\n".join(parts)
    if isinstance(content, dict):
        return _section_body_text(content.get("body"))
    return _section_body_text(content)


def to_sections_array(generated: Any) -> list[dict[str, Any]]:
    from ai_agents.services.proposal_section_generator import extract_sections

    normalized = extract_sections(generated if isinstance(generated, dict) else None)
    out: list[dict[str, Any]] = []
    for idx, key in enumerate(SECTION_ORDER, start=1):
        content = normalized.get(key)
        if not content:
            continue
        out.append({
            "id": key,
            "key": key,
            "order": idx,
            "content": content,
        })
    return out


def _resolve_quote_total(quote_id: int | None) -> Optional[Decimal]:
    if not quote_id:
        return None
    try:
        return Quote.objects.only("total").get(id=quote_id).total
    except Quote.DoesNotExist:
        return None


def _terms_section_from_answers(
    answers: dict[str, Any],
    *,
    client_name: str,
    quote_total: Optional[Decimal] = None,
) -> dict[str, str]:
    billing = answers.get("billing_model") or ""
    body = build_terms_body(
        billing,
        client_name=client_name,
        quote_total=quote_total,
    )
    if body:
        return {"body": body}
    terms_parts = [
        "Assumptions: timely feedback, access to required accounts/assets, and a single consolidated revision round unless otherwise noted.",
        "Out-of-scope work is billed separately after written confirmation.",
        f"Billing model for this proposal: {str(billing).replace('_', ' ') or 'to be confirmed before kickoff'}.",
        "This proposal remains valid through the expiry date on the proposal record. "
        "Preliminary creative remains LFB property until final delivery and payment.",
    ]
    return {"body": "\n\n".join(terms_parts)}


def build_sections_from_answers(
    answers: dict[str, Any],
    *,
    client_name: str,
    contact_name: str,
    title: str = "",
    primary_type: str = "",
    quote_total: Optional[Decimal] = None,
) -> dict[str, dict[str, Any]]:
    """Deterministic answer-driven fallback using structured section payloads."""
    problem = (answers.get("client_problem") or "").strip()
    pov = (answers.get("lfb_pov") or "").strip()
    deliverables = _format_deliverables(answers.get("deliverables"))
    exclusions = (answers.get("custom_exclusions") or "").strip() or "None specified"
    engagement = ", ".join(answers.get("engagement_types") or []) or (primary_type or "engagement")
    verticals = ", ".join(answers.get("verticals") or []) or "their market"
    discovery = answers.get("discovery") or "not specified"
    design_grade = answers.get("design_grade") or ""
    billing = answers.get("billing_model") or ""
    catalyst = answers.get("catalyst") or ""
    referrer = answers.get("referrer_name") or ""
    relationship = answers.get("client_relationship") or ""
    familiarity = answers.get("familiarity") or ""
    decision_style = answers.get("decision_style") or ""
    ambition = answers.get("ambition_vs_stability") or ""

    why_now = ""
    if catalyst == "referral" and referrer:
        why_now = f"This conversation came through {referrer}."
    elif catalyst:
        why_now = f"The catalyst for this work is {catalyst.replace('_', ' ')}."

    relationship_line = (
        "As an existing partner, this proposal builds on what we already know about how you work."
        if relationship == "existing"
        else "As a new relationship, this proposal is grounded in what you shared in our discovery conversation."
    )

    letter_bits = [
        f"Dear {contact_name},",
        "",
        f"Thank you for the chance to put a clear proposal in front of {client_name}"
        + (f" for {title}" if title else "")
        + ".",
        relationship_line,
    ]
    if problem:
        letter_bits.append(f"You described the core challenge as: {problem}")
    if why_now:
        letter_bits.append(why_now)
    if pov:
        letter_bits.append(
            f"Our take is straightforward: {pov} That perspective shapes everything that follows."
        )
    letter_bits.extend(["", "Best,", "Michael"])

    context_parts = [
        f"{client_name} operates in {verticals}. This proposal focuses on a "
        f"{engagement.replace('_', ' ')} engagement.",
    ]
    if problem:
        context_parts.append(problem)
    if why_now:
        context_parts.append(why_now)
    if decision_style == "data_driven":
        context_parts.append(
            "Decisions will be framed around measurable outcomes, benchmarks, and clear ROI signals."
        )
    elif decision_style == "vision_driven":
        context_parts.append(
            "The work is framed around the future state you described - ambition first, then the path to get there."
        )
    elif decision_style == "pragmatic":
        context_parts.append(
            "We keep this direct: problem, approach, deliverables, and commercial terms - no fluff."
        )

    pov_parts = []
    if pov:
        pov_parts.append(pov)
    else:
        pov_parts.append(
            "The typical approach treats this as a one-off deliverable. "
            "LFB builds durable systems that keep working after launch."
        )
    if ambition == "ambition":
        pov_parts.append("The voice of this engagement is growth-oriented and forward-looking.")
    elif ambition == "stability":
        pov_parts.append("The voice of this engagement prioritizes reliability and steady execution.")
    if familiarity == "cold":
        pov_parts.append(
            "Because this is an early relationship, we lead with proof, clarity, and specific recommendations."
        )
    elif familiarity in ("hot", "embedded"):
        pov_parts.append(
            "You already know how we work, so this proposal skips the pitch and goes straight to plan and scope."
        )

    approach_parts = [
        f"Discovery status: {discovery.replace('_', ' ')}. "
        "We will lock direction early, then execute in clear phases with approval gates.",
    ]
    if design_grade:
        approach_parts.append(
            f"Design grade for this engagement is {design_grade.replace('_', ' ')} - "
            "creative ambition and production effort will match that level."
        )
    if billing:
        approach_parts.append(
            f"Commercial model: {billing.replace('_', ' ')}. "
            + (
                "Unused retainer hours do not roll over."
                if "retainer" in str(billing).lower()
                else "Billing follows the model agreed in this proposal."
            )
        )
    if problem:
        approach_parts.append(
            f"Every phase is anchored to the problem you named: {problem[:400]}"
            + ("..." if len(problem) > 400 else "")
        )

    return {
        "personal_letter": {"body": "\n\n".join(letter_bits)},
        "context": {"body": "\n\n".join(p for p in context_parts if p)},
        "point_of_view": {"body": "\n\n".join(p for p in pov_parts if p)},
        "approach": {"body": "\n\n".join(p for p in approach_parts if p)},
        "scope_of_work": {"included": deliverables, "excluded": exclusions},
        "timeline": _timeline_content_from_answers(answers.get("timeline")),
        "terms": _terms_section_from_answers(
            answers,
            client_name=client_name,
            quote_total=quote_total,
        ),
    }


def _extract_sections(payload: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    from ai_agents.services.proposal_section_generator import extract_sections

    return extract_sections(payload)


def _merge_sections_with_answers(
    llm_sections: dict[str, dict[str, Any]],
    answers: dict[str, Any],
    *,
    client_name: str,
    contact_name: str,
    title: str = "",
    primary_type: str = "",
    quote_total: Optional[Decimal] = None,
) -> dict[str, dict[str, Any]]:
    fallback = build_sections_from_answers(
        answers,
        client_name=client_name,
        contact_name=contact_name,
        title=title,
        primary_type=primary_type,
        quote_total=quote_total,
    )
    merged = dict(fallback)
    merged.update(llm_sections)
    billing = (answers.get("billing_model") or "").strip()
    if billing:
        body = build_terms_body(
            billing,
            client_name=client_name,
            quote_total=quote_total,
        )
        if body:
            merged["terms"] = {"body": body}
    return merged


def generate_sections_for_interview(interview: ProposalInterview) -> dict[str, Any]:
    """
    Generate 7 proposal sections from interview answers via the shared
    AI section generator (same path as GenerateProposalSectionsTool).
    """
    from ai_agents.services.proposal_section_generator import (
        generate_proposal_sections,
        why_now_from_interview_answers,
    )

    validation = validate_answers(interview.answers or {})
    if not validation["valid"]:
        return {
            "error": "Interview is incomplete",
            "validation": validation,
        }

    answers = interview.answers or {}
    client_name = _resolve_client_name(interview)
    contact_name = _resolve_contact_name(interview)
    project_type = map_engagement_to_project_type(interview.primary_type)
    tone = build_tone_from_answers(answers)
    interview_context = build_interview_context_text(interview)

    verticals = answers.get("verticals") or []
    client_industry = ", ".join(verticals) if isinstance(verticals, list) else str(verticals or "")

    result = generate_proposal_sections(
        client_name=client_name,
        contact_name=contact_name,
        project_type=project_type,
        quote_id=interview.quote_id,
        project_description=answers.get("client_problem") or None,
        why_now=why_now_from_interview_answers(answers) or None,
        client_industry=client_industry or None,
        tone=tone or None,
        interview_context=interview_context,
        prefer_empty_on_failure=True,
    )

    if result.get("error") and not interview.quote_id:
        # Standalone path shouldn't hard-fail on missing quote.
        pass
    elif result.get("error") and interview.quote_id:
        logger.warning(
            "Section generation error for interview %s: %s",
            interview.id,
            result.get("error"),
        )

    llm_sections = _extract_sections(result.get("sections"))
    quote_total = _resolve_quote_total(interview.quote_id)
    sections = _merge_sections_with_answers(
        llm_sections,
        answers,
        client_name=client_name,
        contact_name=contact_name,
        title=interview.title or "",
        primary_type=interview.primary_type or "",
        quote_total=quote_total,
    )
    interview.generated_sections = sections
    interview.save(update_fields=["generated_sections", "updated_at"])

    # Keep HITL cache warm when quote-backed so create_proposal_from_quote still works.
    if interview.quote_id and llm_sections:
        from ai_agents.tools.proposal_creation_tools import _cache_sections

        _cache_sections(
            interview.quote_id,
            {k: _section_content_to_text(k, v) for k, v in sections.items()},
        )

    section_previews = {
        k: (txt[:200] + "..." if len(txt) > 200 else txt)
        for k, txt in ((k, _section_content_to_text(k, v)) for k, v in sections.items())
        if txt
    }
    return {
        "interview_id": interview.id,
        "primary_type": interview.primary_type,
        "sections": sections,
        "section_previews": result.get("section_previews") or section_previews,
        "total_chars": sum(len(_section_content_to_text(k, v)) for k, v in sections.items()),
        "llm_fallback": bool(result.get("llm_fallback")) or not bool(llm_sections),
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


def _build_injection_tokens(
    interview: ProposalInterview,
    *,
    sections: dict[str, dict[str, Any]],
) -> dict[str, str]:
    """Build GrapesJS/HTML token map from interview + quote + Q&A sections."""
    from quoting.services.proposal_builder import (
        build_line_items_html,
        build_service_lines_html,
        determine_investment_section_type,
    )

    client = interview.client
    client_email = client.email if client else ""
    client_name = _resolve_client_name(interview)
    contact_name = _resolve_contact_name(interview)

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

    merged_sections = _merge_sections_with_answers(
        _extract_sections(sections),
        interview.answers or {},
        client_name=client_name,
        contact_name=contact_name,
        title=interview.title or "",
        primary_type=interview.primary_type or "",
        quote_total=_resolve_quote_total(interview.quote_id),
    )
    for key in SECTION_KEYS:
        section_text = _section_content_to_text(key, merged_sections.get(key))
        tokens[key] = section_text
        if key == "personal_letter":
            tokens["intro_letter"] = section_text
        if key == "context":
            tokens["opportunity_summary"] = section_text
    return tokens


def _resolve_template_for_proposal(
    interview: ProposalInterview,
    *,
    template_id: int | None = None,
) -> ProposalTemplate | dict[str, str]:
    if template_id:
        tmpl = ProposalTemplate.objects.filter(id=template_id).first()
        if not tmpl:
            return {"error": f"ProposalTemplate {template_id} not found"}
        return tmpl
    tmpl = pick_template_for_interview(interview)
    if not tmpl:
        return {"error": "No ProposalTemplate found. Run seed_proposal_templates."}
    return tmpl


def _compose_interview_designs(
    interview: ProposalInterview,
    tmpl: ProposalTemplate,
    *,
    sections: dict[str, dict[str, Any]],
) -> tuple[dict, str, dict[str, str]]:
    """Inject tokens + always attach a visible Q&A narrative block."""
    from quoting.services.proposal_builder import (
        build_interview_narrative_html,
        build_quote_investment_html,
        ensure_quote_investment_section,
        inject_grapes_content,
        inject_html_content,
        prepend_interview_narrative_section,
    )

    tokens = _build_injection_tokens(interview, sections=sections)
    section_map = {k: tokens.get(k, "") for k in SECTION_KEYS}
    populated_json = inject_grapes_content(tmpl.json_design or {}, tokens)
    populated_json = prepend_interview_narrative_section(
        populated_json,
        title=tokens.get("title") or interview.title or "Proposal",
        client_name=tokens.get("client_name") or _resolve_client_name(interview),
        sections=section_map,
    )
    if interview.quote_id:
        populated_json = ensure_quote_investment_section(populated_json, tokens)

    narrative_html = build_interview_narrative_html(
        title=tokens.get("title") or interview.title or "Proposal",
        client_name=tokens.get("client_name") or _resolve_client_name(interview),
        sections=section_map,
    )
    template_html = inject_html_content(tmpl.html_design or "", tokens)
    investment_html = (
        build_quote_investment_html(tokens) if interview.quote_id else ""
    )

    parts = [p for p in (narrative_html, investment_html, template_html) if (p or "").strip()]
    populated_html = "\n".join(parts) if parts else template_html
    return populated_json, populated_html, tokens


def _refresh_proposal_content(
    interview: ProposalInterview,
    proposal: Proposal,
    *,
    sections: dict[str, dict[str, Any]],
    template_id: int | None = None,
) -> dict[str, Any]:
    """Keep proposal metadata current without regenerating GrapesJS content."""
    _ = sections
    _ = template_id
    if interview.title and proposal.title != interview.title:
        proposal.title = interview.title
        proposal.save(update_fields=["title", "updated_at"])
    return {"proposal": proposal}


def create_proposal_from_interview(
    interview: ProposalInterview,
    *,
    template_id: int | None = None,
    sections: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Create a plain draft Proposal from a completed interview."""
    validation = validate_answers(interview.answers or {})
    if not validation["valid"]:
        return {"error": "Interview is incomplete", "validation": validation}

    _ = template_id

    if interview.proposal_id:
        proposal = interview.proposal
        return {
            "already_exists": True,
            "interview_id": interview.id,
            "proposal": proposal,
            "generated_sections": interview.generated_sections or {},
        }

    if interview.quote_id:
        try:
            quote = Quote.objects.select_related("proposal").get(id=interview.quote_id)
            if hasattr(quote, "proposal") and quote.proposal is not None:
                gen_result = generate_sections_for_interview(interview)
                if gen_result.get("error"):
                    return gen_result
                interview.proposal = quote.proposal
                interview.save(update_fields=["proposal", "updated_at"])
                return {
                    "already_exists": True,
                    "interview_id": interview.id,
                    "proposal": quote.proposal,
                    "sections_refreshed": True,
                    "generated_sections": gen_result.get("sections") or interview.generated_sections,
                    "llm_fallback": bool(gen_result.get("llm_fallback")),
                }
        except Quote.DoesNotExist:
            return {"error": f"Quote {interview.quote_id} not found"}

    resolved_sections = sections or interview.generated_sections
    gen_meta: dict[str, Any] = {}
    if not resolved_sections:
        gen_result = generate_sections_for_interview(interview)
        if gen_result.get("error"):
            return gen_result
        resolved_sections = gen_result.get("sections", {})
        gen_meta = gen_result

    client = interview.client
    client_email = client.email if client else ""
    quote = Quote.objects.filter(id=interview.quote_id).first() if interview.quote_id else None
    title = interview.title or (quote.title if quote and quote.title else f"{_resolve_client_name(interview)} - Proposal")

    with transaction.atomic():
        proposal = Proposal.objects.create(
            quote=quote,
            client=client,
            title=title,
            client_email=client_email,
            html_design="",
            json_design={},
            status=ProposalStatusChoices.DRAFT,
        )
        interview.proposal = proposal
        interview.save(update_fields=["proposal", "updated_at"])

    return {
        "interview_id": interview.id,
        "proposal": proposal,
        "generated_sections": interview.generated_sections or resolved_sections,
        "llm_fallback": bool(gen_meta.get("llm_fallback")),
    }


def _fmt_currency(value) -> str:
    if value is None:
        return "$0.00"
    try:
        return f"${format_money(value)}"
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
    One-shot: validate all answers, create interview, and generate sections.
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

    _ = template_id

    gen_result = generate_sections_for_interview(interview)
    if gen_result.get("error"):
        return gen_result

    sections_payload = gen_result.get("sections") or interview.generated_sections or {}
    return {
        "interview_id": interview.id,
        "already_exists": False,
        "generated_sections": sections_payload,
        "sections": to_sections_array(sections_payload),
        "llm_fallback": bool(gen_result.get("llm_fallback")),
    }
