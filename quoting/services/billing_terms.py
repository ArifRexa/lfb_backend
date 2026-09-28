"""
Deterministic proposal terms bodies keyed by interview billing_model.

Source of truth for the Investment / terms narrative when billing_model is set
(see proposal_interview._merge_sections_with_answers).
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Optional

OUT_OF_SCOPE_RATE = "$200/hr"

# Aligns with ai_agents/vault/default_rules/pricing_terms.md project size bands.
_SMALL_MAX = Decimal("7500")
_MEDIUM_MAX = Decimal("28000")


def _normalize_billing_model(value: Any) -> str:
    raw = (value or "").strip().lower()
    if raw in ("project", "retainer", "hourly", "hybrid"):
        return raw
    return ""


def _format_client_name(client_name: str) -> str:
    name = (client_name or "").strip()
    return name or "the client"


def _project_payment_clause(quote_total: Optional[Decimal]) -> str:
    if quote_total is not None:
        try:
            total = Decimal(str(quote_total))
        except Exception:
            total = None
    else:
        total = None

    if total is None or total <= 0:
        return (
            "Payment will be split 50% at kickoff and 50% upon final delivery."
        )
    if total <= _SMALL_MAX:
        return "Payment will be split 50% at kickoff and 50% at completion."
    if total <= _MEDIUM_MAX:
        return "Payment will be split 50% at kickoff and 50% upon final delivery."
    return (
        "Payment will be split 30% at kickoff, 30% at asset delivery, "
        "and 40% at system rollout."
    )


def _payment_clause_for_model(billing_model: str, quote_total: Optional[Decimal]) -> str:
    if billing_model == "project":
        return (
            "This engagement is billed as a fixed-fee project. "
            + _project_payment_clause(quote_total)
        )
    if billing_model == "retainer":
        return (
            "This engagement is billed on a monthly retainer. The retainer fee is "
            "invoiced at the start of each billing period and covers the agreed "
            "hours or capacity for that period. Unused retainer hours do not roll over "
            "(use-it-or-lose-it within the billing period). Work beyond the retainer "
            f"scope or cap is out-of-scope unless agreed in writing (typically at {OUT_OF_SCOPE_RATE})."
        )
    if billing_model == "hourly":
        return (
            "This engagement is billed time and materials at the agreed hourly rate(s). "
            "Hours worked are typically invoiced monthly (or on another cadence we agree in writing). "
            "Estimates are non-binding; fees follow approved time."
        )
    if billing_model == "hybrid":
        return (
            "This engagement combines a monthly retainer with project add-ons. The retainer "
            "is invoiced at the start of each billing period; unused retainer hours do not roll over. "
            "One-off scopes, rush work, or production passes outside the retainer are quoted "
            "separately and may follow fixed-fee milestone billing where applicable."
        )
    return "Payment terms will be confirmed before kickoff."


def _standard_commercial_clauses() -> str:
    return (
        f"Any out-of-scope work will be billed at {OUT_OF_SCOPE_RATE} with prior approval. "
        "Scope changes will be flagged within 24 hours of request. "
        "This estimate is valid for 30 days from issuance. "
        "Invoices are payable within 30 days. "
        "We require 7 business days lead time for design and 2 weeks from design approval "
        "for production. Digital assets require 3 business days notice."
    )


def _assumptions_paragraph(client_name: str) -> str:
    client = _format_client_name(client_name)
    return (
        f"Assumptions include timely feedback and approvals from {client}, "
        "access to required accounts and assets, and a single consolidated revision round "
        "unless otherwise noted."
    )


def _ip_paragraph() -> str:
    return "All rights remain LFB's property until invoices are paid in full."


def build_terms_body(
    billing_model: Any,
    *,
    client_name: str = "",
    quote_total: Optional[Decimal] = None,
) -> str:
    """
    Full terms section body for proposal injection, tailored to billing_model.

    When billing_model is empty, returns a minimal placeholder (callers should
    prefer LLM terms in that case).
    """
    model = _normalize_billing_model(billing_model)
    if not model:
        return ""

    parts = [
        _assumptions_paragraph(client_name),
        _payment_clause_for_model(model, quote_total),
        _standard_commercial_clauses(),
        _ip_paragraph(),
    ]
    return "\n\n".join(parts)
