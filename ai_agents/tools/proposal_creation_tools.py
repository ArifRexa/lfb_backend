"""
Proposal creation tools for the QuoteAgent.

Two tools:
1. GenerateProposalSectionsTool  — read-only. LLM generates 7 text sections
   (personal_letter, context, point_of_view, approach, scope_of_work, timeline, terms)
   using vault-based rules. Project-type-aware (seo/website/campaign/merchandise/other).

2. CreateProposalFromQuoteTool   — HITL write. Picks the right ProposalTemplate,
   injects all tokens (generated text + quote numbers), creates quoting.Proposal,
   and returns the proposal_id + public_token URL.
"""

from __future__ import annotations

import logging
from decimal import Decimal
from typing import Any, Dict, Optional, Type

from asgiref.sync import sync_to_async
from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from ai_agents.tools._scope import client_must

logger = logging.getLogger(__name__)

def _cache_sections(quote_id: int, sections: Dict[str, str]) -> None:
    """Store generated sections in Django cache (survives HITL approval wait)."""
    from django.core.cache import cache
    cache.set(f"proposal_sections:{quote_id}", sections, timeout=3600)


def _pop_cached_sections(quote_id: int) -> Optional[Dict[str, str]]:
    """Retrieve and remove cached sections for a quote."""
    from django.core.cache import cache
    key = f"proposal_sections:{quote_id}"
    sections = cache.get(key)
    if sections:
        cache.delete(key)
    return sections


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _fmt(value) -> str:
    if value is None:
        return "$0.00"
    try:
        return f"${Decimal(str(value)):,.2f}"
    except Exception:
        return str(value)


def _quote_context_text(quote) -> str:
    """Build a compact text summary of the quote for the LLM generation prompt."""
    from quoting.models import Quote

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
            f"  - {li.quantity}× {product_name} ({li.category or '—'}) "
            f"@ {_fmt(li.client_unit_price)}/unit = {_fmt(li.line_total)} | Vendor: {vendor_name}"
        )

    service_lines = list(quote.service_lines.all())
    if service_lines:
        lines.append("")
        lines.append("Service Lines:")
        for svc in service_lines:
            lines.append(f"  - {svc.description}: {_fmt(svc.line_total)}")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Tool 1 — GenerateProposalSectionsTool (read-only, no HITL)
# ---------------------------------------------------------------------------

class GenerateProposalSectionsInput(BaseModel):
    quote_id: int = Field(description="ID of the Quote to generate proposal content for")
    client_name: Optional[str] = Field(
        default=None,
        description="Override client name if different from quote.client.name",
    )
    client_contact_name: Optional[str] = Field(
        default=None,
        description="First name of the client contact (for personal letter). Falls back to client name.",
    )
    project_type: Optional[str] = Field(
        default="other",
        description="Project type: seo, website, campaign, merchandise, or other. Drives section style.",
    )
    project_description: Optional[str] = Field(
        default=None,
        description="2-3 sentence summary of what the client needs.",
    )
    why_now: Optional[str] = Field(
        default=None,
        description="What's driving this project — a problem, an opportunity, a moment.",
    )
    client_industry: Optional[str] = Field(
        default=None,
        description="What the client does, who their buyers are.",
    )
    tone: Optional[str] = Field(
        default=None,
        description="Tone override. If omitted, rules-based tone is used.",
    )
    interview_context: Optional[str] = Field(
        default=None,
        description="Full interview Q&A context text from ProposalInterview.",
    )


class GenerateProposalSectionsTool(BaseTool):
    """
    Generate 7 proposal sections from a Quote using AI + vault rules.
    Read-only — does not write to DB.
    Returns: dict with keys personal_letter, context, point_of_view, approach,
    scope_of_work, timeline, terms. Also includes backward-compat aliases
    intro_letter and opportunity_summary.
    """

    name: str = "generate_proposal_sections"
    description: str = (
        "Generate 7 proposal text sections (personal letter, context, point of view, "
        "approach, scope of work, timeline, terms) for a given Quote using AI. "
        "Rules-aware and project-type-aware (seo/website/campaign/merchandise/other). "
        "Read-only — does not create anything. "
        "Pass the result sections to create_proposal_from_quote."
    )
    args_schema: Type[BaseModel] = GenerateProposalSectionsInput

    def _run(self, **kwargs) -> Dict[str, Any]:
        return self._generate_sync(**kwargs)

    async def _arun(self, **kwargs) -> Dict[str, Any]:
        return await sync_to_async(self._generate_sync)(**kwargs)

    def _generate_sync(
        self,
        quote_id: int,
        client_name: Optional[str] = None,
        client_contact_name: Optional[str] = None,
        project_type: Optional[str] = "other",
        project_description: Optional[str] = None,
        why_now: Optional[str] = None,
        client_industry: Optional[str] = None,
        tone: Optional[str] = None,
        interview_context: Optional[str] = None,
    ) -> Dict[str, Any]:
        from quoting.models import Quote
        from langchain_openai import ChatOpenAI
        from langchain_core.messages import HumanMessage, SystemMessage
        from ai_agents.services.proposal_skills import compose_rules_prompt
        import json as _json

        try:
            quote = Quote.objects.select_related("client", "prepared_by").prefetch_related(
                "line_items__product", "line_items__vendor", "service_lines"
            ).get(id=quote_id)
        except Quote.DoesNotExist:
            return {"error": f"Quote {quote_id} not found"}

        resolved_client_name = (
            client_name
            or (quote.client.name if quote.client else None)
            or "Valued Client"
        )
        resolved_contact_name = (
            client_contact_name
            or resolved_client_name.split()[0]
        )
        resolved_project_type = project_type or "other"

        quote_context = _quote_context_text(quote)
        rules_prompt = compose_rules_prompt(project_type=resolved_project_type)

        system_parts = [
            "You are a senior proposal writer for LFB (Loaded For Bear), a creative agency "
            "in Memphis, TN that delivers branded merchandise, website design/development, "
            "SEO strategy, and marketing campaigns. The founder is Michael Carpenter.\n\n"
            "You write long-form, high-quality proposals that read like a narrative — "
            "not a menu of services. Every section must be substantive, specific to the "
            "client's situation, and written in Michael's voice: professional but "
            "conversational, confident without being salesy, direct and declarative.\n\n"
            "CRITICAL LENGTH REQUIREMENT: Each section must be AT LEAST 3-5 substantial "
            "paragraphs (except timeline which can use phases). One-sentence sections are "
            "unacceptable. The total proposal should fill 8-12 pages when formatted. "
            "Write as if this proposal needs to win a $10K-$50K engagement.",
        ]
        if rules_prompt:
            system_parts.append(rules_prompt)
        if tone:
            system_parts.append(f"Tone override: {tone}")
        system_parts.append(
            "\nOutput ONLY valid JSON with these exact keys: "
            "personal_letter, context, point_of_view, approach, scope_of_work, timeline, terms. "
            "Each value is plain text with paragraph breaks (use \\n\\n between paragraphs). "
            "No markdown formatting, no headers, no bullet markers. No extra keys."
        )
        system = "\n\n".join(system_parts)

        prompt_parts = [
            f"Write a complete, detailed proposal for this quote:\n\n{quote_context}",
            f"Client company: {resolved_client_name}",
            f"Client contact (first name): {resolved_contact_name}",
            f"Project type: {resolved_project_type}",
        ]
        if project_description:
            prompt_parts.append(f"Project description: {project_description}")
        if why_now:
            prompt_parts.append(f"Why now: {why_now}")
        if client_industry:
            prompt_parts.append(f"Client industry: {client_industry}")
        if interview_context:
            prompt_parts.append(
                f"Proposal interview answers (use these to shape every section):\n{interview_context}"
            )
        prompt_parts.append(
            "\nReturn JSON with these keys. EACH section must be detailed and substantive:\n\n"

            "- personal_letter: A warm, personal letter addressed to the client contact by "
            "first name. 3-5 paragraphs. Reference their specific situation, what you "
            "discussed, why this project matters to them. Show you understand their business. "
            "End with 'Best,\\nMichael'. Do NOT be generic — mention the client's industry, "
            "their specific challenge, and why the timing is right.\n\n"

            "- context: 3-5 paragraphs framing why this matters RIGHT NOW for the client. "
            "Describe the landscape they operate in. What has changed in their industry? "
            "What problem or opportunity are they facing? For SEO: explain modern search "
            "landscape. For websites: explain platform limitations. For campaigns: explain "
            "the moment of momentum. Frame the problem fully before any solution. "
            "This section should read like an industry analysis specific to the client.\n\n"

            "- point_of_view: 3-5 paragraphs presenting LFB's perspective on why the "
            "typical approach to this kind of work fails and what works instead. Be specific "
            "and opinionated. For SEO: explain why content volume fails, why clarity wins. "
            "For websites: explain why surface redesigns fail, why rebuilds work. "
            "Include concrete contrasts (current approach vs. proposed approach). "
            "This should feel like a thought leadership piece, not a sales pitch.\n\n"

            "- approach: 4-6 paragraphs describing HOW LFB will execute this project. "
            "Break into named sub-strategies or phases, each with a clear focus statement "
            "and detailed explanation. For websites: Phase 1 Discovery, Phase 2 Design, "
            "Phase 3 Development, Phase 4 QA/Launch — each with specific activities. "
            "For SEO: strategy pillars like Intent Mapping, Regional Strategy, Page "
            "Architecture, Technical Foundation, Content Strategy — each explained in "
            "detail. Include what makes LFB's approach different.\n\n"

            "- scope_of_work: 3-5 paragraphs listing concrete deliverables organized by "
            "category. For websites: Design & Layout items, Visual Integration items, "
            "Production & Delivery items with specific outputs. For SEO: structural "
            "deliverables (page types, content frameworks, technical audits). "
            "Include a Revisions section (e.g., one consolidated round of revisions). "
            "Be specific — not 'website design' but 'custom responsive website with "
            "component library, content integration, analytics setup'.\n\n"

            "- timeline: For website/campaign projects: break into numbered phases with "
            "week ranges from kickoff (e.g., 'Phase 1: Discovery + Architecture — "
            "Weeks 1-2'). Each phase gets a focus statement and key milestones. "
            "For SEO: frame as ongoing infrastructure build with initial milestones. "
            "Include total estimated timeline (e.g., '6-8 weeks from kickoff'). "
            "At minimum 2-3 paragraphs.\n\n"

            "- terms: This must be the longest section. Include ALL of these subsections "
            "as separate paragraphs:\n"
            "  * Assumptions and client responsibilities (content provision, feedback "
            "timelines, access to tools/accounts)\n"
            "  * Scope disclaimer (estimates only, out-of-scope billed at $200/hr, "
            "scope changes flagged within 24 hours)\n"
            "  * Payment schedule (split by project size: 50/50 for small, 30/30/40 "
            "for large)\n"
            "  * Travel (billed as accrued, approved beforehand)\n"
            "  * Lead time (7 business days for design, 2 weeks from approval for "
            "production, 3 days for digital assets)\n"
            "  * Client responsibilities (concise feedback, timely approvals, "
            "consequence of delays)\n"
            "  * Preliminary creative (remains LFB property until final delivery)\n"
            "  * Self-promotion rights (LFB may use work in portfolio)\n"
            "  * Miscellaneous (estimate valid 30 days, invoices payable within 30 days, "
            "rights remain LFB property until paid)"
        )
        prompt = "\n\n".join(prompt_parts)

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
            sections = _json.loads(raw)
        except Exception as exc:
            logger.warning("JSON parse failed for proposal sections: %s — raw: %s", exc, raw[:200])
            sections = {
                "personal_letter": (
                    f"Dear {resolved_contact_name},\n\n"
                    "Thank you for the opportunity to work together. We are pleased to present "
                    "this proposal for your upcoming project.\n\n"
                    "Best,\nMichael"
                ),
                "context": (
                    f"Based on our conversations, {resolved_client_name} is at an important "
                    "inflection point. The timing is right to invest in this work."
                ),
                "point_of_view": (
                    "The typical approach to this kind of work falls short because it treats "
                    "the problem as a one-time project rather than building lasting infrastructure."
                ),
                "approach": (
                    "LFB will execute this in clearly defined phases, each building on the last. "
                    "Our approach prioritizes sustainable results over quick fixes."
                ),
                "scope_of_work": (
                    "Deliverables will be organized by category and confirmed during the "
                    "discovery phase."
                ),
                "timeline": "Timeline to be confirmed during kickoff.",
                "terms": (
                    "A 50% deposit is required to begin. The remaining balance is "
                    "due upon delivery. This proposal is valid for 30 days."
                ),
            }

        # Backward compat aliases
        sections.setdefault("intro_letter", sections.get("personal_letter", ""))
        sections.setdefault("opportunity_summary", sections.get("context", ""))

        # Cache full sections so create_proposal_from_quote can retrieve them
        # without the agent LLM having to relay 14K+ of text.
        _cache_sections(quote_id, sections)

        # Return a compact summary to the agent LLM (not the full 14K).
        section_previews = {
            k: v[:120] + "..." if len(v) > 120 else v
            for k, v in sections.items()
            if k in (
                "personal_letter", "context", "point_of_view",
                "approach", "scope_of_work", "timeline", "terms",
            )
        }

        return {
            "success": True,
            "quote_id": quote_id,
            "client_name": resolved_client_name,
            "project_type": resolved_project_type,
            "sections_generated": list(sections.keys()),
            "section_previews": section_previews,
            "total_chars": sum(len(v) for v in sections.values()),
            "note": "Full sections cached. Call create_proposal_from_quote with this quote_id to build the proposal — sections will be loaded automatically.",
        }


# ---------------------------------------------------------------------------
# Tool 2 — CreateProposalFromQuoteTool (HITL write)
# ---------------------------------------------------------------------------

class CreateProposalFromQuoteInput(BaseModel):
    quote_id: int = Field(description="ID of the Quote to build the proposal from")
    client_email: str = Field(description="Email address to send the proposal to")
    template_id: Optional[int] = Field(
        default=None,
        description="ProposalTemplate ID to use. If omitted, auto-selected based on quote type.",
    )
    valid_days: int = Field(
        default=30,
        description="Number of days until the proposal expires.",
    )


class CreateProposalFromQuoteTool(BaseTool):
    """
    Create a quoting.Proposal from a Quote. HITL approval required.
    Picks the right ProposalTemplate, injects all tokens (AI-generated text + quote data),
    saves html_design + json_design, and returns proposal_id + public URL.
    """

    name: str = "create_proposal_from_quote"
    description: str = (
        "Create a client-facing Proposal from a confirmed Quote. HITL required. "
        "Selects a ProposalTemplate, injects quote data + AI-generated content, "
        "saves html_design + json_design for the GrapesJS editor. "
        "Returns: proposal_id, public_token, edit_url."
    )
    args_schema: Type[BaseModel] = CreateProposalFromQuoteInput

    def _run(self, **kwargs) -> Dict[str, Any]:
        return self._create_sync(**kwargs)

    async def _arun(self, **kwargs) -> Dict[str, Any]:
        return await sync_to_async(self._create_sync)(**kwargs)

    def _create_sync(
        self,
        quote_id: int,
        client_email: str,
        template_id: Optional[int] = None,
        valid_days: int = 30,
    ) -> Dict[str, Any]:
        from datetime import date, timedelta
        from django.db import transaction
        from quoting.models import Quote, ProposalTemplate, Proposal
        from quoting.services.proposal_builder import (
            pick_template_for_quote,
            inject_grapes_content,
            inject_html_content,
            build_line_items_html,
            build_service_lines_html,
            determine_investment_section_type,
        )

        if (denied := client_must()):
            return {"success": False, "error": denied}

        # Pull generated sections from cache (populated by generate_proposal_sections)
        generated_sections = _pop_cached_sections(quote_id)
        if generated_sections:
            logger.info("Loaded cached sections for quote %d (%d chars)",
                        quote_id, sum(len(v) for v in generated_sections.values()))

        # Load quote
        try:
            quote = Quote.objects.select_related("client", "prepared_by").prefetch_related(
                "line_items__product", "line_items__vendor",
                "line_items__pricing_rule", "service_lines",
            ).get(id=quote_id)
        except Quote.DoesNotExist:
            return {"error": f"Quote {quote_id} not found"}

        # Check no duplicate proposal
        if hasattr(quote, "proposal") and quote.proposal is not None:
            p = quote.proposal
            return {
                "success": True,
                "already_exists": True,
                "proposal_id": p.id,
                "status": p.status,
                "public_token": str(p.public_token),
                "message": (
                    f"A proposal already exists for {quote.code} (id={p.id}, status={p.status}). "
                    "Use the existing proposal or delete it first."
                ),
            }

        # Pick template
        if template_id:
            tmpl = ProposalTemplate.objects.filter(id=template_id).first()
            if not tmpl:
                return {"error": f"ProposalTemplate {template_id} not found"}
        else:
            tmpl = pick_template_for_quote(quote)
            if not tmpl:
                return {"error": "No ProposalTemplate found. Run: uv run python manage.py seed_proposal_templates"}

        # Build tokens
        sections = generated_sections or {}
        expiry_date = date.today() + timedelta(days=valid_days)

        client = quote.client
        client_name = client.name if client else client_email.split("@")[0].title()
        prepared_by_name = (
            quote.prepared_by.name if quote.prepared_by else "LFB Creative"
        )

        investment_type = determine_investment_section_type(quote)

        tokens = {
            # Metadata
            "title": quote.title or f"{client_name} — Proposal",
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
            # Pricing tables (still built for metadata/content tools, but frontend Quotation block is primary display)
            "line_items_html": build_line_items_html(quote),
            "service_lines_html": build_service_lines_html(quote),
            # 7 LLM-generated sections (new keys)
            "personal_letter": sections.get(
                "personal_letter",
                sections.get("intro_letter",
                    f"Dear {client_name} team, we are pleased to present this proposal."),
            ),
            "context": sections.get(
                "context",
                sections.get("opportunity_summary",
                    "LFB Creative has prepared a custom solution tailored to your brand and timeline."),
            ),
            "point_of_view": sections.get(
                "point_of_view",
                "Our approach focuses on building lasting infrastructure, not one-time fixes.",
            ),
            "approach": sections.get(
                "approach",
                "We source premium blanks directly from industry-leading suppliers with in-house decoration.",
            ),
            "scope_of_work": sections.get(
                "scope_of_work",
                "Deliverables will be confirmed during the discovery phase.",
            ),
            "timeline": sections.get(
                "timeline",
                "Timeline to be confirmed during kickoff.",
            ),
            "terms": sections.get(
                "terms",
                "A 50% deposit is required to begin production. Balance due upon delivery. Valid for 30 days.",
            ),
            # Backward compat aliases (old templates may still use these)
            "intro_letter": sections.get(
                "intro_letter",
                sections.get("personal_letter", ""),
            ),
            "opportunity_summary": sections.get(
                "opportunity_summary",
                sections.get("context", ""),
            ),
        }

        # Inject tokens into template
        populated_json = inject_grapes_content(tmpl.json_design or {}, tokens)
        populated_html = inject_html_content(tmpl.html_design or "", tokens)

        # Create Proposal record
        with transaction.atomic():
            proposal = Proposal.objects.create(
                quote=quote,
                client_email=client_email,
                html_design=populated_html,
                json_design=populated_json,
                status="draft",
            )

        investment_label = {
            "merchandise": "itemized quote table (product line items)",
            "service": "project fee summary",
            "mixed": "quote table + service fee lines",
        }.get(investment_type, investment_type)

        return {
            "success": True,
            "proposal_id": proposal.id,
            "quote_code": quote.code,
            "client_email": client_email,
            "status": proposal.status,
            "public_token": str(proposal.public_token),
            "edit_url": f"/quotes/{quote.id}/proposal/{proposal.id}",
            "template_used": tmpl.name,
            "investment_section_type": investment_type,
            "tokens_injected": list(tokens.keys()),
            "message": (
                f"Proposal created for {quote.code} (id={proposal.id}). "
                f"The full proposal document is ready in the GrapesJS editor — "
                f"intro letter, opportunity, approach, scope of work, and "
                f"Investment section with {investment_label}. "
                f"Review and edit, then send to {client_email} when ready."
            ),
        }
