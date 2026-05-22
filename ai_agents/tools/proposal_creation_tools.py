"""
Proposal creation tools for the QuoteAgent.

Two tools:
1. GenerateProposalSectionsTool  — read-only. LLM generates the text content
   (intro_letter, opportunity_summary, approach, terms) from a Quote's data.
   Returns a dict of token → generated text.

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
    tone: Optional[str] = Field(
        default="professional and warm",
        description="Tone for the generated content, e.g. 'professional and warm', 'casual', 'formal'",
    )


class GenerateProposalSectionsTool(BaseTool):
    """
    Generate proposal section text (intro letter, opportunity summary, approach, terms)
    from a Quote using AI. Read-only — does not write to DB.
    Returns: dict with keys intro_letter, opportunity_summary, approach, terms.
    """

    name: str = "generate_proposal_sections"
    description: str = (
        "Generate proposal text sections (intro letter, opportunity summary, approach, terms) "
        "for a given Quote using AI. Read-only — does not create anything. "
        "Pass the result tokens to create_proposal_from_quote."
    )
    args_schema: Type[BaseModel] = GenerateProposalSectionsInput

    def _run(
        self,
        quote_id: int,
        client_name: Optional[str] = None,
        tone: str = "professional and warm",
    ) -> Dict[str, Any]:
        return self._generate_sync(quote_id, client_name, tone)

    async def _arun(
        self,
        quote_id: int,
        client_name: Optional[str] = None,
        tone: str = "professional and warm",
    ) -> Dict[str, Any]:
        return await sync_to_async(self._generate_sync)(quote_id, client_name, tone)

    def _generate_sync(
        self,
        quote_id: int,
        client_name: Optional[str],
        tone: str,
    ) -> Dict[str, Any]:
        from quoting.models import Quote
        from langchain_openai import ChatOpenAI
        from langchain_core.messages import HumanMessage, SystemMessage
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

        context = _quote_context_text(quote)

        system = (
            "You are a professional proposal writer for LFB Creative, a branded merchandise "
            "and design agency. Write short, confident, client-facing proposal copy. "
            "Tone: " + tone + ". "
            "Output ONLY valid JSON with these exact keys: "
            "intro_letter, opportunity_summary, approach, terms. "
            "Each value is a plain text paragraph (2-4 sentences). No markdown. No extra keys."
        )

        prompt = (
            f"Write proposal copy for this quote:\n\n{context}\n\n"
            f"Client name: {resolved_client_name}\n\n"
            "Return JSON with: intro_letter (warm opening addressed to the client), "
            "opportunity_summary (what the client needs and why it matters), "
            "approach (how LFB will deliver: sourcing, decoration, quality), "
            "terms (payment: 50% deposit to begin, balance on delivery; validity: 30 days)."
        )

        llm = ChatOpenAI(model="gpt-4o-mini", temperature=0.4)
        response = llm.invoke([SystemMessage(content=system), HumanMessage(content=prompt)])
        raw = response.content.strip()

        # Strip markdown code fences if present
        if raw.startswith("```"):
            raw = raw.split("```")[1]
            if raw.startswith("json"):
                raw = raw[4:]
        raw = raw.strip().rstrip("```").strip()

        try:
            sections = _json.loads(raw)
        except Exception as exc:
            logger.warning("JSON parse failed for proposal sections: %s — raw: %s", exc, raw[:200])
            # Fallback: return minimal defaults so the flow doesn't break
            sections = {
                "intro_letter": (
                    f"Dear {resolved_client_name} team, thank you for the opportunity to work "
                    "together. We are excited to present this proposal for your upcoming project."
                ),
                "opportunity_summary": (
                    f"Based on your request, LFB Creative has prepared a custom merchandise "
                    "solution tailored to your brand and timeline."
                ),
                "approach": (
                    "LFB sources premium blanks directly from industry-leading suppliers at "
                    "volume pricing, with in-house decoration for consistent quality and fast turnaround."
                ),
                "terms": (
                    "A 50% deposit is required to begin production. The remaining balance is "
                    "due upon delivery. This proposal is valid for 30 days from the date of issue."
                ),
            }

        return {
            "success": True,
            "quote_id": quote_id,
            "client_name": resolved_client_name,
            "sections": sections,
        }


# ---------------------------------------------------------------------------
# Tool 2 — CreateProposalFromQuoteTool (HITL write)
# ---------------------------------------------------------------------------

class CreateProposalFromQuoteInput(BaseModel):
    quote_id: int = Field(description="ID of the Quote to build the proposal from")
    client_email: str = Field(description="Email address to send the proposal to")
    generated_sections: Optional[Dict[str, str]] = Field(
        default=None,
        description=(
            "Pre-generated section text from generate_proposal_sections. "
            "Keys: intro_letter, opportunity_summary, approach, terms. "
            "If omitted, generic placeholder text is used."
        ),
    )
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
        generated_sections: Optional[Dict[str, str]] = None,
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
            "line_items_html": build_line_items_html(quote),
            "service_lines_html": build_service_lines_html(quote),
            "intro_letter": sections.get(
                "intro_letter",
                f"Dear {client_name} team, we are pleased to present this proposal for your upcoming merchandise program.",
            ),
            "opportunity_summary": sections.get(
                "opportunity_summary",
                "LFB Creative has prepared a custom solution tailored to your brand and timeline.",
            ),
            "approach": sections.get(
                "approach",
                "We source premium blanks directly from industry-leading suppliers with in-house decoration.",
            ),
            "terms": sections.get(
                "terms",
                "A 50% deposit is required to begin production. Balance due upon delivery. Valid for 30 days.",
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
