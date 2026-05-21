"""
Proposal Builder — token injection and template selection.

Two separate operations:
1. inject_grapes_content(template_json, tokens) — walks the GrapesJS component
   tree and replaces every {{token}} occurrence in `content` fields.
2. inject_html_content(template_html, tokens) — same substitution on the raw HTML string.
3. pick_template_for_quote(quote) — returns the best ProposalTemplate for a quote.
4. build_line_items_html(quote) — renders QuoteLineItem rows as an HTML table.
5. build_service_lines_html(quote) — renders QuoteServiceLine rows as an HTML table.
"""

from __future__ import annotations

import copy
import re
from decimal import Decimal
from typing import Any


# ---------------------------------------------------------------------------
# Token injection
# ---------------------------------------------------------------------------

def _substitute(text: str, tokens: dict[str, str]) -> str:
    """Replace every {{key}} in `text` with the matching value from `tokens`."""
    for key, value in tokens.items():
        text = text.replace(f"{{{{{key}}}}}", str(value) if value is not None else "")
    return text


def _walk_and_inject(node: Any, tokens: dict[str, str]) -> Any:
    """Recursively walk a GrapesJS component dict and substitute tokens in `content` fields."""
    if isinstance(node, dict):
        result = {}
        for k, v in node.items():
            if k == "content" and isinstance(v, str):
                result[k] = _substitute(v, tokens)
            else:
                result[k] = _walk_and_inject(v, tokens)
        return result
    elif isinstance(node, list):
        return [_walk_and_inject(item, tokens) for item in node]
    return node


def inject_grapes_content(template_json: dict, tokens: dict[str, str]) -> dict:
    """Return a new GrapesJS JSON dict with all {{token}} placeholders replaced."""
    return _walk_and_inject(copy.deepcopy(template_json), tokens)


def inject_html_content(template_html: str, tokens: dict[str, str]) -> str:
    """Return the HTML string with all {{token}} placeholders replaced."""
    return _substitute(template_html, tokens)


# ---------------------------------------------------------------------------
# Template selection
# ---------------------------------------------------------------------------

def determine_investment_section_type(quote) -> str:
    """
    Return the type of Investment section to use in the Proposal for this Quote.

    A Proposal is ALWAYS a full document (cover, intro, opportunity, approach,
    scope of work, investment, terms). The Quote is the optional pricing component
    embedded inside the Investment section. This function determines what that
    pricing section looks like:

    'merchandise' — has product line items → show itemized quote table
                    (rows: Item / Category / Color / Qty / Unit Price / Line Total)
    'service'     — service/creative only, no products → show fee summary or range
                    (e.g. "Project Fee: $5,000" or "$28,000–$32,000")
    'mixed'       — both products + services → show itemized table plus fee lines
    """
    line_count = 0
    service_count = 0
    try:
        line_count = quote.line_items.count()
    except Exception:
        pass
    try:
        service_count = quote.service_lines.count()
    except Exception:
        pass

    if line_count > 0 and service_count > 0:
        return "mixed"
    elif line_count > 0:
        return "merchandise"
    else:
        return "service"


def pick_template_for_quote(quote) -> Any:
    """
    Return the best ProposalTemplate for the given Quote.

    Matching strategy (first match wins):
    1. Exact template_type match: merchandise / service / mixed.
    2. Any template (fallback — never returns None if at least one template exists).

    template_type is set by Michael when he saves the template in GrapesJS.
    Bravo uses determine_investment_section_type(quote) to resolve what type is needed.
    """
    from quoting.models import ProposalTemplate

    investment_type = determine_investment_section_type(quote)

    # Prefer an exact template_type match
    exact = ProposalTemplate.objects.filter(template_type=investment_type).order_by("-created_at").first()
    if exact:
        return exact

    # For mixed quotes, also accept a merchandise template as second choice
    if investment_type == "mixed":
        fallback = ProposalTemplate.objects.filter(template_type="merchandise").order_by("-created_at").first()
        if fallback:
            return fallback

    # Last resort: any template
    return ProposalTemplate.objects.order_by("-created_at").first()


# ---------------------------------------------------------------------------
# HTML table builders
# ---------------------------------------------------------------------------

_TABLE_STYLE = (
    'width:100%;border-collapse:collapse;font-size:14px;margin-top:4px;'
)
_TH_STYLE = (
    'background:#1a1a2e;color:#fff;text-align:left;padding:10px 12px;'
    'font-weight:600;font-size:13px;'
)
_TD_STYLE = (
    'padding:10px 12px;border-bottom:1px solid #eeeef5;vertical-align:top;'
)
_TD_RIGHT = _TD_STYLE + 'text-align:right;'


def _fmt_currency(value) -> str:
    if value is None:
        return "—"
    try:
        d = Decimal(str(value))
        return f"${d:,.2f}"
    except Exception:
        return str(value)


def build_line_items_html(quote) -> str:
    """Render QuoteLineItem rows as a styled HTML table."""
    items = list(
        quote.line_items.select_related("product", "vendor", "pricing_rule").all()
    )
    if not items:
        return ""

    rows = []
    for li in items:
        product_name = (
            li.product.name[:60] if li.product else li.description or "—"
        )
        vendor_name = li.vendor.name if li.vendor else "—"
        rows.append(
            f'<tr>'
            f'<td style="{_TD_STYLE}">{product_name}</td>'
            f'<td style="{_TD_STYLE}">{li.category.title() if li.category else "—"}</td>'
            f'<td style="{_TD_STYLE}">{li.color or "—"}</td>'
            f'<td style="{_TD_RIGHT}">{li.quantity:,}</td>'
            f'<td style="{_TD_RIGHT}">{_fmt_currency(li.client_unit_price)}</td>'
            f'<td style="{_TD_RIGHT}">{_fmt_currency(li.line_total)}</td>'
            f'<td style="{_TD_STYLE}">{vendor_name}</td>'
            f'</tr>'
        )

    return (
        f'<table class="line-items" style="{_TABLE_STYLE}">'
        f'<thead><tr>'
        f'<th style="{_TH_STYLE}">Item</th>'
        f'<th style="{_TH_STYLE}">Category</th>'
        f'<th style="{_TH_STYLE}">Color</th>'
        f'<th style="{_TH_STYLE}">Qty</th>'
        f'<th style="{_TH_STYLE}">Unit Price</th>'
        f'<th style="{_TH_STYLE}">Line Total</th>'
        f'<th style="{_TH_STYLE}">Vendor</th>'
        f'</tr></thead>'
        f'<tbody>{"".join(rows)}</tbody>'
        f'</table>'
    )


def build_service_lines_html(quote) -> str:
    """Render QuoteServiceLine rows as a styled HTML table (empty string if none)."""
    service_lines = list(quote.service_lines.all())
    if not service_lines:
        return ""

    rows = []
    for svc in service_lines:
        rows.append(
            f'<tr>'
            f'<td style="{_TD_STYLE}">{svc.description or "Service"}</td>'
            f'<td style="{_TD_RIGHT}">{svc.quantity:,}</td>'
            f'<td style="{_TD_RIGHT}">{_fmt_currency(svc.client_rate)}</td>'
            f'<td style="{_TD_RIGHT}">{_fmt_currency(svc.line_total)}</td>'
            f'</tr>'
        )

    return (
        f'<table class="line-items" style="{_TABLE_STYLE};margin-top:12px;">'
        f'<thead><tr>'
        f'<th style="{_TH_STYLE}">Service</th>'
        f'<th style="{_TH_STYLE}">Qty</th>'
        f'<th style="{_TH_STYLE}">Unit Rate</th>'
        f'<th style="{_TH_STYLE}">Total</th>'
        f'</tr></thead>'
        f'<tbody>{"".join(rows)}</tbody>'
        f'</table>'
    )
