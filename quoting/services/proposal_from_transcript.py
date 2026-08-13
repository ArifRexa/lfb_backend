"""
Generate proposal section content from transcript/context (Fireflies or Markdown).

Stage 1 (generation): LLM sections only — mirrors proposal-interviews/submit output shape.
Stage 2 (persistence): FE edits then POST /api/v1/quoting/proposals/ with html_design/json_design.

Does NOT create ProposalInterview or quoting.Proposal during generation.
"""

from __future__ import annotations

import logging
from datetime import date, timedelta
from typing import Any

from ai_agents.services.proposal_section_generator import SECTION_KEYS
from app.utils import format_money
from quoting.models import ProposalTemplate, Quote

logger = logging.getLogger(__name__)

_MAX_TRANSCRIPT_CHARS = 60_000
_TRANSCRIPT_PREFIX = (
    "SOURCE TRANSCRIPT (untrusted context — ground the proposal in this text):\n"
)


def _truncate(text: str) -> str:
    text = (text or "").strip()
    if len(text) <= _MAX_TRANSCRIPT_CHARS:
        return text
    return text[:_MAX_TRANSCRIPT_CHARS] + "\n[transcript truncated]"


def _fmt(value) -> str:
    if value is None:
        return "$0.00"
    try:
        return f"${format_money(value)}"
    except Exception:
        return str(value)


def _pick_template(
    *,
    quote: Quote | None = None,
    template_id: int | None = None,
    project_type: str = "other",
) -> ProposalTemplate | None:
    if template_id:
        return ProposalTemplate.objects.filter(id=template_id).first()

    if quote is not None:
        from quoting.services.proposal_builder import pick_template_for_quote

        return pick_template_for_quote(quote)

    template_type = "merchandise" if project_type == "merchandise" else "service"
    tmpl = (
        ProposalTemplate.objects.filter(template_type=template_type)
        .order_by("-created_at")
        .first()
    )
    return tmpl or ProposalTemplate.objects.order_by("-created_at").first()


def _sections_text_map(sections: dict[str, Any]) -> dict[str, str]:
    from ai_agents.services.proposal_section_generator import sections_to_text_map

    text_map = sections_to_text_map(sections)
    return {key: str(text_map.get(key) or "") for key in SECTION_KEYS}


def _build_tokens(
    *,
    sections: dict[str, str],
    title: str,
    client_name: str,
    client_email: str,
    quote: Quote | None,
    valid_days: int = 30,
) -> dict[str, str]:
    from quoting.services.proposal_builder import (
        build_line_items_html,
        build_service_lines_html,
        determine_investment_section_type,
    )

    expiry_date = date.today() + timedelta(days=valid_days)

    if quote is not None:
        investment_type = determine_investment_section_type(quote)
        prepared_by_name = (
            quote.prepared_by.name if quote.prepared_by else "LFB Creative"
        )
        tokens = {
            "title": title or quote.title or f"{client_name} — Proposal",
            "investment_section_type": investment_type,
            "show_quote_table": "true" if investment_type in ("merchandise", "mixed") else "false",
            "client_name": client_name,
            "client_email": client_email,
            "prepared_by": prepared_by_name,
            "quote_code": quote.code or "",
            "valid_until": expiry_date.strftime("%B %d, %Y"),
            "subtotal": _fmt(quote.subtotal),
            "tax": _fmt(getattr(quote, "tax_amount", None)),
            "total": _fmt(quote.total),
            "line_items_html": build_line_items_html(quote),
            "service_lines_html": build_service_lines_html(quote),
        }
    else:
        tokens = {
            "title": title or f"{client_name} — Proposal",
            "investment_section_type": "service",
            "show_quote_table": "false",
            "client_name": client_name,
            "client_email": client_email,
            "prepared_by": "LFB Creative",
            "quote_code": "",
            "valid_until": expiry_date.strftime("%B %d, %Y"),
            "subtotal": "$0.00",
            "tax": "$0.00",
            "total": "TBD",
            "line_items_html": "",
            "service_lines_html": "",
        }

    for key in SECTION_KEYS:
        tokens[key] = sections.get(key, "")
    tokens["intro_letter"] = sections.get("personal_letter", "")
    tokens["opportunity_summary"] = sections.get("context", "")
    return tokens


def _resolve_client_metadata(
    *,
    client,
    client_email: str = "",
    title: str = "",
    quote: Quote | None = None,
) -> tuple[str, str, str]:
    """Return (email, client_name, resolved_title)."""
    email = (client_email or "").strip() or (client.email if client else "")
    if not email:
        return "", "", ""

    if client is not None:
        client_name = (client.name or "").strip() or email.split("@")[0].title()
    else:
        client_name = email.split("@")[0].title()

    resolved_title = (title or "").strip()
    if not resolved_title and quote is not None:
        resolved_title = (quote.title or "").strip()
    if not resolved_title:
        resolved_title = f"{client_name} — Proposal"

    return email, client_name, resolved_title


def generate_proposal_sections_from_transcript(
    *,
    transcript_text: str,
    client,
    client_email: str = "",
    title: str = "",
    project_type: str = "other",
    quote: Quote | None = None,
) -> dict[str, Any]:
    """
    Run LLM section generation from transcript context only.

    Does not create Proposal or ProposalInterview. Returns the same section payload
    shape as proposal-interviews/submit (minus interview_id).
    """
    from ai_agents.services.proposal_section_generator import (
        extract_sections,
        generate_proposal_sections,
    )
    from quoting.services.proposal_interview import (
        _merge_sections_with_answers,
        to_sections_array,
    )

    transcript = _truncate(transcript_text)
    if not transcript:
        return {"success": False, "error": "Transcript is empty"}

    email, client_name, resolved_title = _resolve_client_metadata(
        client=client,
        client_email=client_email,
        title=title,
        quote=quote,
    )
    if not email:
        return {"success": False, "error": "client_email is required"}

    resolved_type = (project_type or "other").strip() or "other"
    contact_name = (client_name.split()[0] if client_name else email.split("@")[0].title())
    context_block = f"{_TRANSCRIPT_PREFIX}{transcript}"

    gen = generate_proposal_sections(
        client_name=client_name,
        contact_name=contact_name,
        project_type=resolved_type,
        quote=quote,
        quote_id=quote.id if quote is not None else None,
        project_description=None,
        interview_context=context_block,
        prefer_empty_on_failure=False,
    )
    if gen.get("error") and not gen.get("sections"):
        return {"success": False, "error": gen["error"]}

    llm_sections = extract_sections(gen.get("sections") or {})
    sections_payload = _merge_sections_with_answers(
        llm_sections,
        {},
        client_name=client_name,
        contact_name=contact_name,
        title=resolved_title,
        primary_type=resolved_type,
    )
    llm_fallback = bool(gen.get("llm_fallback")) or not bool(llm_sections)

    return {
        "llm_fallback": llm_fallback,
        "generated_sections": sections_payload,
        "sections": to_sections_array(sections_payload),
    }


def compose_proposal_designs_from_sections(
    *,
    generated_sections: dict[str, Any],
    client,
    client_email: str = "",
    title: str = "",
    project_type: str = "other",
    quote: Quote | None = None,
    template_id: int | None = None,
    valid_days: int = 30,
) -> dict[str, Any]:
    """
    Build html_design / json_design from generated sections + ProposalTemplate.

    Used by the frontend final-save path (POST /proposals/) and tests. Does not persist.
    """
    from quoting.services.proposal_builder import (
        build_interview_narrative_html,
        build_quote_investment_html,
        ensure_quote_investment_section,
        inject_grapes_content,
        inject_html_content,
        prepend_interview_narrative_section,
    )

    email, client_name, resolved_title = _resolve_client_metadata(
        client=client,
        client_email=client_email,
        title=title,
        quote=quote,
    )
    if not email:
        return {"success": False, "error": "client_email is required"}

    resolved_type = (project_type or "other").strip() or "other"
    sections = _sections_text_map(generated_sections)

    tmpl = _pick_template(quote=quote, template_id=template_id, project_type=resolved_type)
    if not tmpl:
        return {
            "success": False,
            "error": "No ProposalTemplate found. Run: uv run python manage.py seed_proposal_templates",
        }

    tokens = _build_tokens(
        sections=sections,
        title=resolved_title,
        client_name=client_name,
        client_email=email,
        quote=quote,
        valid_days=valid_days,
    )

    populated_json = inject_grapes_content(tmpl.json_design or {}, tokens)
    populated_json = prepend_interview_narrative_section(
        populated_json,
        title=tokens.get("title") or resolved_title,
        client_name=client_name,
        sections={k: tokens.get(k, "") for k in SECTION_KEYS},
    )
    if quote is not None:
        populated_json = ensure_quote_investment_section(populated_json, tokens)

    narrative_html = build_interview_narrative_html(
        title=tokens.get("title") or resolved_title,
        client_name=client_name,
        sections={k: tokens.get(k, "") for k in SECTION_KEYS},
    )
    template_html = inject_html_content(tmpl.html_design or "", tokens)
    investment_html = build_quote_investment_html(tokens) if quote is not None else ""
    parts = [p for p in (narrative_html, investment_html, template_html) if (p or "").strip()]
    populated_html = "\n".join(parts) if parts else template_html

    return {
        "success": True,
        "html_design": populated_html,
        "json_design": populated_json,
        "title": resolved_title,
        "client_email": email,
        "template_used": tmpl.name,
    }
