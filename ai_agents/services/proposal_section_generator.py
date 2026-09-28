"""
Shared proposal section generation for QuoteAgent tools and ProposalInterview.

Canonical path:
  compose_rules_prompt → get_llm(fast=True) → compact JSON prompt → json.loads

Callers:
  - GenerateProposalSectionsTool (quote-backed, caches for HITL create)
  - quoting.services.proposal_interview (quote or standalone + answer merge)
"""

from __future__ import annotations

import json
import logging
from typing import Any, Optional

from langchain_core.messages import HumanMessage, SystemMessage

from ai_agents.utils.llm_content import coerce_to_text
from app.utils import format_money

logger = logging.getLogger(__name__)

SECTION_KEYS = (
    "personal_letter",
    "context",
    "point_of_view",
    "approach",
    "scope_of_work",
    "timeline",
    "terms",
)


def _parse_llm_json_object(content: Any) -> dict[str, Any]:
    """Parse LLM JSON, tolerating markdown fences and trailing prose."""
    raw = coerce_to_text(content).strip()
    if raw.startswith("```"):
        raw = raw.split("```")[1]
        if raw.lstrip().lower().startswith("json"):
            raw = raw.lstrip()[4:]
    raw = raw.strip().rstrip("```").strip()
    if not raw:
        raise ValueError("Empty LLM JSON payload")
    try:
        parsed = json.loads(raw)
    except Exception:
        start, end = raw.find("{"), raw.rfind("}")
        if start == -1 or end <= start:
            raise
        parsed = json.loads(raw[start : end + 1])
    if not isinstance(parsed, dict):
        raise ValueError("LLM JSON payload is not an object")
    return parsed


_SYSTEM_VOICE = (
    "You are a senior proposal writer for LFB (Loaded For Bear), a creative agency "
    "in Memphis, TN. Founder: Michael Carpenter. Write narrative proposal sections "
    "in Michael's voice - professional, conversational, confident, direct. "
    "Each section must be substantive and specific to this client (3-5 paragraphs "
    "except timeline). Plain text only; use \\n\\n between paragraphs. No markdown."
)

_SECTION_SPEC = (
    "Return ONLY valid JSON with keys: "
    "personal_letter, context, point_of_view, approach, scope_of_work, timeline, terms.\\n"
    "Use this exact object shape:\\n"
    "- personal_letter: { body } where body is a warm letter to contact first name ending with Best,\\nMichael\\n"
    "- context: { body } for why this matters now for the client\\n"
    "- point_of_view: { body } for LFB's opinionated POV (use interview lfb_pov when provided)\\n"
    "- approach: { body } for how LFB will execute (phases / pillars)\\n"
    "- scope_of_work: { included, excluded } where both are plain text\\n"
    "- timeline: { intro, phases } where phases is an array of { name, range, description }\\n"
    "- terms: { body } covering assumptions, payment, out-of-scope at $200/hr, lead times, IP. "
    "If interview context specifies a billing model (project / retainer / hourly / hybrid), "
    "the payment paragraph must match that model — never use fixed-fee milestone splits "
    "for retainer, hourly, or hybrid."
)


def build_quote_context_text(quote) -> str:
    """Compact quote summary for the section-generation prompt."""
    from decimal import Decimal

    def _fmt(value) -> str:
        if value is None:
            return "$0.00"
        try:
            return f"${format_money(value)}"
        except Exception:
            return str(value)

    lines = [
        f"Quote: {quote.code}",
        f"Client: {quote.client.name if quote.client else 'Unknown'}",
        f"Title: {quote.title or 'Merchandise Proposal'}",
        f"Subtotal: {_fmt(quote.subtotal)}",
        f"Tax: {_fmt(quote.tax_amount)}",
        f"Total: {_fmt(quote.total)}",
        "",
        "Line Items:",
    ]
    for li in quote.line_items.select_related("product", "vendor", "pricing_rule").all():
        product_name = li.product.name[:60] if li.product else li.description or "Item"
        vendor_name = li.vendor.name if li.vendor else "LFB"
        lines.append(
            f"  - {li.quantity}× {product_name} ({li.category or '-'}) "
            f"@ {_fmt(li.client_unit_price)}/unit = {_fmt(li.line_total)} | Vendor: {vendor_name}"
        )

    service_lines = list(quote.service_lines.all())
    if service_lines:
        lines.append("")
        lines.append("Service Lines:")
        for svc in service_lines:
            lines.append(f"  - {svc.description}: {_fmt(svc.line_total)}")

    return "\n".join(lines)


def _strip_text(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if value is None:
        return ""
    return str(value).strip()


def _normalize_scope(value: Any) -> dict[str, str] | None:
    if isinstance(value, dict):
        included = _strip_text(value.get("included"))
        excluded = _strip_text(value.get("excluded"))
        if included or excluded:
            return {"included": included, "excluded": excluded}
        return None
    text = _strip_text(value)
    if not text:
        return None
    return {"included": text, "excluded": ""}


def _normalize_timeline(value: Any) -> dict[str, Any] | None:
    if isinstance(value, dict):
        intro = _strip_text(value.get("intro"))
        phases_raw = value.get("phases")
        phases: list[dict[str, str]] = []
        if isinstance(phases_raw, list):
            for phase in phases_raw:
                if not isinstance(phase, dict):
                    continue
                name = _strip_text(phase.get("name"))
                phase_range = _strip_text(phase.get("range"))
                description = _strip_text(phase.get("description"))
                if name or phase_range or description:
                    phases.append(
                        {
                            "name": name,
                            "range": phase_range,
                            "description": description,
                        }
                    )
        if intro or phases:
            return {"intro": intro, "phases": phases}
        return None
    text = _strip_text(value)
    if not text:
        return None
    return {"intro": text, "phases": []}


def normalize_section_content(key: str, value: Any) -> dict[str, Any] | None:
    """Normalize one section to the structured API shape."""
    if key == "scope_of_work":
        return _normalize_scope(value)
    if key == "timeline":
        return _normalize_timeline(value)

    if isinstance(value, dict):
        body = _strip_text(value.get("body"))
        if body:
            return {"body": body}
        return None

    body = _strip_text(value)
    if body:
        return {"body": body}
    return None


def extract_sections(payload: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """Keep only normalized, non-empty section keys."""
    if not payload:
        return {}
    out: dict[str, dict[str, Any]] = {}
    for key in SECTION_KEYS:
        normalized = normalize_section_content(key, payload.get(key))
        if normalized:
            out[key] = normalized
    return out


def _section_to_text(key: str, value: Any) -> str:
    normalized = normalize_section_content(key, value)
    if not normalized:
        return ""
    if key == "scope_of_work":
        included = _strip_text(normalized.get("included"))
        excluded = _strip_text(normalized.get("excluded"))
        parts = []
        if included:
            parts.append(f"Included:\n{included}")
        if excluded:
            parts.append(f"Excluded:\n{excluded}")
        return "\n\n".join(parts)
    if key == "timeline":
        intro = _strip_text(normalized.get("intro"))
        phases = normalized.get("phases") or []
        phase_lines = []
        for phase in phases:
            if not isinstance(phase, dict):
                continue
            name = _strip_text(phase.get("name")) or "Phase"
            phase_range = _strip_text(phase.get("range"))
            description = _strip_text(phase.get("description"))
            pieces = [name]
            if phase_range:
                pieces.append(f"({phase_range})")
            if description:
                pieces.append(f"- {description}")
            phase_lines.append(" ".join(pieces))
        parts = []
        if intro:
            parts.append(intro)
        if phase_lines:
            parts.append("\n".join(phase_lines))
        return "\n\n".join(parts)
    return _strip_text(normalized.get("body"))


def sections_to_text_map(sections: dict[str, Any] | None) -> dict[str, str]:
    out: dict[str, str] = {}
    if not sections:
        return out
    for key in SECTION_KEYS:
        text = _section_to_text(key, sections.get(key))
        if text:
            out[key] = text
    return out


def generic_fallback_sections(
    *,
    client_name: str,
    contact_name: str,
) -> dict[str, dict[str, Any]]:
    """Soft boilerplate used when LLM fails and no interview answers exist."""
    return {
        "personal_letter": {
            "body": (
                f"Dear {contact_name},\n\n"
                "Thank you for the opportunity to work together. We are pleased to present "
                "this proposal for your upcoming project.\n\n"
                "Best,\nMichael"
            )
        },
        "context": {
            "body": (
                f"Based on our conversations, {client_name} is at an important "
                "inflection point. The timing is right to invest in this work."
            )
        },
        "point_of_view": {
            "body": (
                "The typical approach to this kind of work falls short because it treats "
                "the problem as a one-time project rather than building lasting infrastructure."
            )
        },
        "approach": {
            "body": (
                "LFB will execute this in clearly defined phases, each building on the last. "
                "Our approach prioritizes sustainable results over quick fixes."
            )
        },
        "scope_of_work": {
            "included": (
                "Deliverables will be organized by category and confirmed during the "
                "discovery phase."
            ),
            "excluded": "",
        },
        "timeline": {"intro": "Timeline to be confirmed during kickoff.", "phases": []},
        "terms": {
            "body": (
                "A 50% deposit is required to begin. The remaining balance is "
                "due upon delivery. This proposal is valid for 30 days."
            )
        },
    }


def _build_why_now_from_answers(answers: dict[str, Any] | None) -> str:
    if not answers:
        return ""
    catalyst = (answers.get("catalyst") or "").strip()
    referrer = (answers.get("referrer_name") or "").strip()
    if catalyst == "referral" and referrer:
        return f"Referral from {referrer}"
    if catalyst:
        return catalyst.replace("_", " ")
    return ""


def generate_proposal_sections(
    *,
    client_name: str,
    contact_name: str,
    project_type: str = "other",
    quote=None,
    quote_id: Optional[int] = None,
    project_description: Optional[str] = None,
    why_now: Optional[str] = None,
    client_industry: Optional[str] = None,
    tone: Optional[str] = None,
    interview_context: Optional[str] = None,
    prefer_empty_on_failure: bool = False,
) -> dict[str, Any]:
    """
    Generate the 7 narrative proposal sections.

    Returns:
      {
        "success": bool,
        "sections": dict[str, dict],
        "section_previews": dict[str, str],
        "llm_fallback": bool,
        "client_name": str,
        "project_type": str,
        "quote_id": int | None,
        "error": str | None,
      }
    """
    from ai_agents.agents.base import get_llm
    from ai_agents.observability.invoke import invoke_with_trace
    from ai_agents.services.proposal_skills import compose_rules_prompt

    resolved_project_type = project_type or "other"
    resolved_client = (client_name or "").strip() or "Valued Client"
    resolved_contact = (contact_name or "").strip() or resolved_client.split()[0]

    # Lazy-load quote when only an id was provided.
    if quote is None and quote_id:
        from quoting.models import Quote

        try:
            quote = Quote.objects.select_related("client", "prepared_by").prefetch_related(
                "line_items__product", "line_items__vendor", "service_lines"
            ).get(id=quote_id)
        except Quote.DoesNotExist:
            return {
                "success": False,
                "error": f"Quote {quote_id} not found",
                "sections": {},
                "section_previews": {},
                "llm_fallback": False,
                "client_name": resolved_client,
                "project_type": resolved_project_type,
                "quote_id": quote_id,
            }

    quote_context = ""
    resolved_quote_id = quote_id
    if quote is not None:
        quote_context = build_quote_context_text(quote)
        resolved_quote_id = getattr(quote, "id", quote_id)
        if not (client_name or "").strip() and getattr(quote, "client", None):
            resolved_client = quote.client.name or resolved_client
        if not (contact_name or "").strip():
            resolved_contact = resolved_client.split()[0]

    rules_prompt = compose_rules_prompt(project_type=resolved_project_type)

    system_parts = [_SYSTEM_VOICE]
    if rules_prompt:
        # Keep rules, but avoid blowing the prompt - take a compact slice if huge.
        system_parts.append(rules_prompt if len(rules_prompt) < 12000 else rules_prompt[:12000])
    if tone:
        system_parts.append(f"Tone guidance: {tone}")
    if interview_context:
        system_parts.append(
            "Interview answers are the SOURCE OF TRUTH. Ground every section in them - "
            "do not invent a generic agency pitch.\n\n"
            f"{interview_context}"
        )
    system_parts.append(_SECTION_SPEC)
    system = "\n\n".join(system_parts)

    human_parts = [
        f"Client company: {resolved_client}",
        f"Client contact (first name): {resolved_contact}",
        f"Project type: {resolved_project_type}",
    ]
    if quote_context:
        human_parts.append(f"Quote summary:\n{quote_context}")
    if project_description:
        human_parts.append(f"Project description: {project_description}")
    if why_now:
        human_parts.append(f"Why now: {why_now}")
    if client_industry:
        human_parts.append(f"Client industry: {client_industry}")
    human_parts.append("Write the proposal JSON now.")
    human = "\n\n".join(human_parts)

    llm_fallback = False
    sections: dict[str, dict[str, Any]] = {}

    try:
        llm = get_llm(fast=True, temperature=0.4, max_tokens=6000)
        response = invoke_with_trace(
            llm,
            [SystemMessage(content=system), HumanMessage(content=human)],
            operation_name="generate_proposal_sections",
            agent_name="proposal_generator",
            phase="llm",
            fast=True,
        )
        parsed = _parse_llm_json_object(response.content)
        sections = extract_sections(parsed)
        if not sections:
            raise ValueError("LLM returned no usable section keys")
    except Exception as exc:
        logger.warning(
            "Proposal section generation failed (quote_id=%s): %s",
            resolved_quote_id,
            exc,
        )
        llm_fallback = True
        if prefer_empty_on_failure or interview_context:
            sections = {}
        else:
            sections = generic_fallback_sections(
                client_name=resolved_client,
                contact_name=resolved_contact,
            )

    text_map = sections_to_text_map(sections)

    previews = {
        k: (v[:120] + "..." if len(v) > 120 else v)
        for k, v in text_map.items()
        if k in SECTION_KEYS
    }

    return {
        "success": True,
        "sections": sections,
        "sections_text": text_map,
        "section_previews": previews,
        "sections_generated": list(sections.keys()),
        "total_chars": sum(len(v) for v in text_map.values() if isinstance(v, str)),
        "llm_fallback": llm_fallback,
        "client_name": resolved_client,
        "project_type": resolved_project_type,
        "quote_id": resolved_quote_id,
        "error": None,
        "note": (
            "LLM unavailable; used fallback sections."
            if llm_fallback
            else "Full sections ready for proposal creation."
        ),
    }


def why_now_from_interview_answers(answers: dict[str, Any] | None) -> str:
    """Public helper so interview callers map catalyst correctly (not lfb_pov)."""
    return _build_why_now_from_answers(answers)

