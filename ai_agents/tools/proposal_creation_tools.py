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
from app.utils import format_money

logger = logging.getLogger(__name__)

def _cache_sections(quote_id: int, sections: Dict[str, Any]) -> None:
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
        return f"${format_money(value)}"
    except Exception:
        return str(value)


def _quote_context_text(quote) -> str:
    """Build a compact text summary of the quote for the LLM generation prompt."""
    from ai_agents.services.proposal_section_generator import build_quote_context_text

    return build_quote_context_text(quote)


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
        from ai_agents.services.proposal_section_generator import generate_proposal_sections

        result = generate_proposal_sections(
            quote_id=quote_id,
            client_name=client_name or "",
            contact_name=client_contact_name or "",
            project_type=project_type or "other",
            project_description=project_description,
            why_now=why_now,
            client_industry=client_industry,
            tone=tone,
            interview_context=interview_context,
            prefer_empty_on_failure=bool(interview_context),
        )
        if result.get("error") and not result.get("sections"):
            return {"error": result["error"]}

        sections = result.get("sections") or {}
        sections_text = result.get("sections_text") or {}
        _cache_sections(quote_id, sections_text or sections)

        return {
            "success": True,
            "quote_id": quote_id,
            "client_name": result.get("client_name"),
            "project_type": result.get("project_type"),
            "sections_generated": result.get("sections_generated", list(sections.keys())),
            "section_previews": result.get("section_previews", {}),
            "total_chars": result.get("total_chars", 0),
            "llm_fallback": bool(result.get("llm_fallback")),
            "note": (
                "Full sections cached. Call create_proposal_from_quote with this quote_id "
                "to build the proposal — sections will be loaded automatically."
            ),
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
            build_quote_investment_html,
            ensure_quote_investment_section,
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

        # Inject tokens into template and ensure Investment / quote pricing section exists
        populated_json = inject_grapes_content(tmpl.json_design or {}, tokens)
        populated_json = ensure_quote_investment_section(populated_json, tokens)
        template_html = inject_html_content(tmpl.html_design or "", tokens)
        investment_html = build_quote_investment_html(tokens)
        if investment_html and "data-proposal-quote-section" not in (template_html or ""):
            populated_html = f"{template_html}\n{investment_html}" if template_html.strip() else investment_html
        else:
            populated_html = template_html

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
