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

from app.utils import format_money


# ---------------------------------------------------------------------------
# Token injection
# ---------------------------------------------------------------------------

def _substitute(text: str, tokens: dict[str, str]) -> str:
    """Replace every {{key}} in `text` with the matching value from `tokens`."""
    for key, value in tokens.items():
        text = text.replace(f"{{{{{key}}}}}", str(value) if value is not None else "")
    return text


def format_section_html(text: str) -> str:
    """Turn plain multi-paragraph section text into HTML paragraphs for GrapesJS/HTML."""
    import html as _html

    raw = (text or "").strip()
    if not raw:
        return ""
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", raw) if p.strip()]
    if len(paragraphs) <= 1:
        paragraphs = [line.strip() for line in raw.split("\n") if line.strip()] or [raw]
    return "".join(f"<p>{_html.escape(p)}</p>" for p in paragraphs)


# Component attribute ids used by seeded templates for narrative sections.
_SECTION_CONTENT_IDS = {
    "personal_letter": (
        "commercial-personal-letter-content",
        "executive-personal-letter-content",
        "strategy-personal-letter-content",
    ),
    "context": (
        "ikt08",
        "commercial-context-content",
        "executive-context-content",
        "strategy-context-content",
    ),
    "point_of_view": (
        "commercial-point-of-view-content",
        "executive-point-of-view-content",
        "strategy-point-of-view-content",
    ),
    "approach": (
        "idgeg",
        "commercial-approach-content",
        "executive-approach-content",
        "strategy-approach-content",
    ),
    "scope_of_work": (
        "commercial-scope-of-work-content",
        "executive-scope-of-work-content",
        "strategy-scope-of-work-content",
    ),
    "timeline": (
        "commercial-timeline-content",
        "executive-timeline-content",
        "strategy-timeline-content",
    ),
    "terms": (
        "iua87z",
        "commercial-terms-content",
        "executive-terms-content",
        "strategy-terms-content",
    ),
}


def _walk_and_inject(node: Any, tokens: dict[str, str]) -> Any:
    """Recursively walk a GrapesJS tree and substitute {{tokens}} in every string."""
    if isinstance(node, dict):
        result = {}
        for k, v in node.items():
            if isinstance(v, str):
                result[k] = _substitute(v, tokens)
            else:
                result[k] = _walk_and_inject(v, tokens)
        return result
    if isinstance(node, list):
        return [_walk_and_inject(item, tokens) for item in node]
    return node


def _force_section_nodes(node: Any, section_html: dict[str, str]) -> Any:
    """
    Overwrite known narrative section nodes even if the template lost {{tokens}}.
    Matches by component attribute id or by exact leftover {{token}} content.
    """
    if isinstance(node, list):
        return [_force_section_nodes(item, section_html) for item in node]

    if not isinstance(node, dict):
        return node

    attrs = node.get("attributes") if isinstance(node.get("attributes"), dict) else {}
    node_id = str(attrs.get("id") or "")
    content = node.get("content") if isinstance(node.get("content"), str) else None

    replacement = None
    for key, html_value in section_html.items():
        if not html_value:
            continue
        token = f"{{{{{key}}}}}"
        ids = _SECTION_CONTENT_IDS.get(key, ())
        if node_id in ids or content == token:
            replacement = html_value
            break

    if replacement is not None:
        # Block containers render HTML; convert bare textnodes to divs.
        if node.get("type") == "textnode":
            node = {
                "type": "default",
                "tagName": "div",
                "content": replacement,
                "components": [],
            }
        else:
            # Clear child textnodes so leftover {{tokens}} / static copy don't win.
            node = {
                **node,
                "content": replacement,
                "components": [],
            }

    return {k: _force_section_nodes(v, section_html) for k, v in node.items()}


def inject_grapes_content(template_json: dict, tokens: dict[str, str]) -> dict:
    """Return a new GrapesJS JSON dict with all {{token}} placeholders replaced."""
    cloned = copy.deepcopy(template_json)
    injected = _walk_and_inject(cloned, tokens)

    section_keys = (
        "personal_letter",
        "context",
        "point_of_view",
        "approach",
        "scope_of_work",
        "timeline",
        "terms",
    )
    section_html = {
        key: format_section_html(tokens.get(key, ""))
        for key in section_keys
        if tokens.get(key)
    }
    if section_html:
        injected = _force_section_nodes(injected, section_html)

    # Quote pricing HTML must live on div.content, not textnodes.
    if tokens.get("line_items_html") or tokens.get("service_lines_html"):
        injected = _force_quote_html_nodes(injected, tokens)
    return injected


def inject_html_content(template_html: str, tokens: dict[str, str]) -> str:
    """Return the HTML string with all {{token}} placeholders replaced."""
    html_tokens = dict(tokens)
    for key in (
        "personal_letter",
        "context",
        "point_of_view",
        "approach",
        "scope_of_work",
        "timeline",
        "terms",
        "intro_letter",
        "opportunity_summary",
    ):
        if key in html_tokens and html_tokens[key]:
            # Avoid double-wrapping if already HTML.
            val = str(html_tokens[key])
            if "<p>" not in val:
                html_tokens[key] = format_section_html(val)
    return _substitute(template_html, html_tokens)


def build_interview_narrative_html(
    *,
    title: str,
    client_name: str,
    sections: dict[str, str],
) -> str:
    """Self-contained HTML proposal body so Q&A content is always visible."""
    import html as _html

    parts = [
        "<article class='lfb-interview-proposal' "
        "style='font-family:Georgia,serif;max-width:800px;margin:0 auto;padding:32px;"
        "color:#0f172a;line-height:1.7'>",
        f"<h1 style='font-size:32px;line-height:1.2'>{_html.escape(title or 'Proposal')}</h1>",
        f"<p style='color:#64748b'>Prepared for {_html.escape(client_name or 'Client')}</p>",
    ]
    labels = [
        ("personal_letter", "Personal Letter"),
        ("context", "Context"),
        ("point_of_view", "Point of View"),
        ("approach", "Approach"),
        ("scope_of_work", "Scope of Work"),
        ("timeline", "Timeline"),
        ("terms", "Terms"),
    ]
    for key, label in labels:
        body = format_section_html(sections.get(key, ""))
        if not body:
            continue
        parts.append("<section style='margin:28px 0'>")
        parts.append(
            f"<h2 style='font-size:22px;margin:0 0 12px'>{_html.escape(label)}</h2>"
        )
        parts.append(body)
        parts.append("</section>")
    parts.append("</article>")
    return "\n".join(parts)


def _find_section_parent_list(node: Any) -> list | None:
    """Locate the GrapesJS components list that holds top-level <section> nodes."""
    if isinstance(node, dict):
        comps = node.get("components")
        if isinstance(comps, list) and any(
            isinstance(c, dict) and c.get("tagName") == "section" for c in comps
        ):
            return comps
        for child in comps or []:
            found = _find_section_parent_list(child)
            if found is not None:
                return found
    elif isinstance(node, list):
        for child in node:
            found = _find_section_parent_list(child)
            if found is not None:
                return found
    return None


def prepend_interview_narrative_section(
    template_json: dict,
    *,
    title: str,
    client_name: str,
    sections: dict[str, str],
) -> dict:
    """
    Insert a Q&A narrative block near the top of the GrapesJS page so the editor
    always shows interview-specific content (not just static template chrome).
    """
    import html as _html

    cloned = copy.deepcopy(template_json)
    pages = cloned.get("pages") or []
    if not pages:
        return cloned

    root = (pages[0].get("frames") or [{}])[0].get("component")
    parent = _find_section_parent_list(root)
    if parent is None:
        return cloned

    body_parts = []
    labels = [
        ("personal_letter", "Personal Letter"),
        ("context", "Context / Opportunity"),
        ("point_of_view", "Point of View"),
        ("approach", "Approach"),
        ("scope_of_work", "Scope of Work"),
        ("timeline", "Timeline"),
        ("terms", "Terms"),
    ]
    for key, label in labels:
        text = (sections.get(key) or "").strip()
        if not text:
            continue
        body_parts.append(
            {
                "type": "default",
                "tagName": "div",
                "style": {"marginBottom": "24px"},
                "components": [
                    {
                        "type": "text",
                        "tagName": "h3",
                        "style": {
                            "fontSize": "18px",
                            "margin": "0 0 8px",
                            "color": "#0f172a",
                        },
                        "components": [
                            {"type": "textnode", "content": label},
                        ],
                    },
                    {
                        "type": "default",
                        "tagName": "div",
                        "content": format_section_html(text),
                        "style": {
                            "fontSize": "15px",
                            "lineHeight": "1.7",
                            "color": "#334155",
                        },
                        "components": [],
                    },
                ],
            }
        )

    if not body_parts:
        return cloned

    narrative = {
        "type": "default",
        "tagName": "section",
        "attributes": {
            "id": "lfb-interview-narrative",
            "data-template-row-id": "interview-narrative",
        },
        "style": {
            "padding": "40px 60px",
            "backgroundColor": "#ffffff",
            "borderBottom": "1px solid #e2e8f0",
        },
        "components": [
            {
                "type": "default",
                "tagName": "div",
                "style": {"maxWidth": "800px", "margin": "0 auto"},
                "components": [
                    {
                        "type": "text",
                        "tagName": "p",
                        "style": {
                            "margin": "0 0 8px",
                            "fontSize": "12px",
                            "letterSpacing": ".12em",
                            "textTransform": "uppercase",
                            "color": "#64748b",
                        },
                        "components": [
                            {
                                "type": "textnode",
                                "content": "From interview answers",
                            }
                        ],
                    },
                    {
                        "type": "text",
                        "tagName": "h2",
                        "style": {
                            "margin": "0 0 8px",
                            "fontSize": "28px",
                            "color": "#0f172a",
                        },
                        "components": [
                            {
                                "type": "textnode",
                                "content": _html.escape(title or "Proposal"),
                            }
                        ],
                    },
                    {
                        "type": "text",
                        "tagName": "p",
                        "style": {"margin": "0 0 24px", "color": "#64748b"},
                        "components": [
                            {
                                "type": "textnode",
                                "content": (
                                    f"Prepared for {_html.escape(client_name or 'Client')}"
                                ),
                            }
                        ],
                    },
                    *body_parts,
                ],
            }
        ],
    }

    insert_at = 1 if parent else 0
    parent.insert(min(insert_at, len(parent)), narrative)
    return cloned


def build_quote_investment_html(tokens: dict[str, str]) -> str:
    """Standalone Investment HTML block for quote-backed proposals."""
    import html as _html

    line_items = tokens.get("line_items_html") or ""
    service_lines = tokens.get("service_lines_html") or ""
    if not line_items and not service_lines and not tokens.get("total"):
        return ""

    title = _html.escape(tokens.get("title") or "Investment")
    quote_code = _html.escape(tokens.get("quote_code") or "")
    subtotal = _html.escape(tokens.get("subtotal") or "$0.00")
    tax = _html.escape(tokens.get("tax") or "$0.00")
    total = _html.escape(tokens.get("total") or "$0.00")
    valid_until = _html.escape(tokens.get("valid_until") or "TBD")

    meta = []
    if quote_code:
        meta.append(f"Quote {quote_code}")
    if valid_until:
        meta.append(f"Valid until {valid_until}")
    meta_line = " · ".join(meta)

    return (
        '<section data-proposal-quote-section="true" data-template-row-id="investment" '
        'style="padding:40px 60px;background:#ffffff;border-top:1px solid #e2e8f0">'
        '<div style="max-width:900px;margin:0 auto">'
        f'<p style="margin:0 0 8px;font-size:12px;letter-spacing:.12em;text-transform:uppercase;'
        f'color:#64748b">Investment</p>'
        f'<h2 style="margin:0 0 8px;font-size:28px;color:#0f172a">{title}</h2>'
        f'<p style="margin:0 0 20px;color:#64748b">{meta_line}</p>'
        f"{line_items}"
        f"{service_lines}"
        '<div style="margin-top:16px;font-size:15px;color:#0f172a">'
        f"<strong>Subtotal:</strong> {subtotal} &nbsp;|&nbsp; "
        f"<strong>Tax:</strong> {tax} &nbsp;|&nbsp; "
        f"<strong>Total:</strong> {total}"
        "</div></div></section>"
    )


def _json_has_investment_section(node: Any) -> bool:
    """True if GrapesJS tree already has an investment / quote pricing section."""
    if isinstance(node, dict):
        attrs = node.get("attributes") if isinstance(node.get("attributes"), dict) else {}
        row_id = str(attrs.get("data-template-row-id") or "")
        node_id = str(attrs.get("id") or "")
        if row_id == "investment" or node_id in {"iiv-section", "iiv-line-items"}:
            return True
        if attrs.get("data-proposal-quote-section"):
            return True
        content = node.get("content") if isinstance(node.get("content"), str) else ""
        if "line-items" in content or "{{line_items_html}}" in content:
            return True
        for child in node.get("components") or []:
            if _json_has_investment_section(child):
                return True
        for v in node.values():
            if isinstance(v, (dict, list)) and _json_has_investment_section(v):
                return True
    elif isinstance(node, list):
        return any(_json_has_investment_section(item) for item in node)
    return False


def make_investment_section_component(tokens: dict[str, str]) -> dict:
    """GrapesJS Investment section with quote tables + totals."""
    line_items = tokens.get("line_items_html") or ""
    service_lines = tokens.get("service_lines_html") or ""
    return {
        "type": "default",
        "tagName": "section",
        "attributes": {
            "id": "iiv-section",
            "data-template-row-id": "investment",
            "data-proposal-quote-section": "true",
        },
        "style": {
            "padding": "40px 60px",
            "backgroundColor": "#ffffff",
            "borderTop": "1px solid #e2e8f0",
        },
        "components": [
            {
                "type": "default",
                "tagName": "div",
                "style": {"maxWidth": "900px", "margin": "0 auto"},
                "components": [
                    {
                        "type": "text",
                        "tagName": "p",
                        "style": {
                            "margin": "0 0 8px",
                            "fontSize": "12px",
                            "letterSpacing": ".12em",
                            "textTransform": "uppercase",
                            "color": "#64748b",
                        },
                        "components": [{"type": "textnode", "content": "Investment"}],
                    },
                    {
                        "type": "text",
                        "tagName": "h2",
                        "style": {
                            "margin": "0 0 8px",
                            "fontSize": "28px",
                            "color": "#0f172a",
                        },
                        "components": [
                            {
                                "type": "textnode",
                                "content": tokens.get("title") or "Investment",
                            }
                        ],
                    },
                    {
                        "type": "default",
                        "tagName": "div",
                        "attributes": {"id": "iiv-line-items"},
                        "content": line_items,
                        "components": [],
                    },
                    {
                        "type": "default",
                        "tagName": "div",
                        "attributes": {"id": "iiv-service-lines"},
                        "content": service_lines,
                        "components": [],
                    },
                    {
                        "type": "default",
                        "tagName": "div",
                        "attributes": {"id": "iiv-totals"},
                        "style": {"marginTop": "16px", "fontSize": "15px"},
                        "components": [
                            {
                                "type": "textnode",
                                "content": (
                                    f"Subtotal: {tokens.get('subtotal') or '$0.00'} | "
                                    f"Tax: {tokens.get('tax') or '$0.00'} | "
                                    f"Total: {tokens.get('total') or '$0.00'}"
                                ),
                            }
                        ],
                    },
                ],
            }
        ],
    }


def ensure_quote_investment_section(
    template_json: dict,
    tokens: dict[str, str],
) -> dict:
    """
    Ensure quote-backed proposals include an Investment / quote pricing section.

    If the template already has an investment block, leave it (tokens should already
    be injected). Otherwise insert a full section before Terms / near the end.
    """
    line_items = tokens.get("line_items_html") or ""
    service_lines = tokens.get("service_lines_html") or ""
    has_pricing = bool(line_items or service_lines or tokens.get("quote_code") or tokens.get("total"))
    if not has_pricing:
        return template_json

    cloned = copy.deepcopy(template_json)
    if _json_has_investment_section(cloned):
        # Still force HTML into known investment content nodes (textnodes can't render tables).
        return _force_quote_html_nodes(cloned, tokens)

    pages = cloned.get("pages") or []
    if not pages:
        return cloned
    root = (pages[0].get("frames") or [{}])[0].get("component")
    parent = _find_section_parent_list(root)
    if parent is None:
        return cloned

    section = make_investment_section_component(tokens)

    insert_at = len(parent)
    for i, child in enumerate(parent):
        if not isinstance(child, dict):
            continue
        attrs = child.get("attributes") if isinstance(child.get("attributes"), dict) else {}
        row_id = str(attrs.get("data-template-row-id") or "")
        node_id = str(attrs.get("id") or "")
        if row_id in {"commercial-terms", "terms"} or "terms" in row_id or node_id in {
            "iwd8wk",
            "commercial-terms",
        }:
            insert_at = i
            break
    parent.insert(insert_at, section)
    return cloned


def _force_quote_html_nodes(node: Any, tokens: dict[str, str]) -> Any:
    """Put quote HTML tables onto div content (not textnodes) for known ids."""
    html_by_id = {
        "iiv-line-items": tokens.get("line_items_html") or "",
        "iiv-service-lines": tokens.get("service_lines_html") or "",
    }
    if isinstance(node, list):
        return [_force_quote_html_nodes(item, tokens) for item in node]
    if not isinstance(node, dict):
        return node

    attrs = node.get("attributes") if isinstance(node.get("attributes"), dict) else {}
    node_id = str(attrs.get("id") or "")
    content = node.get("content") if isinstance(node.get("content"), str) else None

    for key, html_value in (
        ("line_items_html", tokens.get("line_items_html") or ""),
        ("service_lines_html", tokens.get("service_lines_html") or ""),
    ):
        token = f"{{{{{key}}}}}"
        if content == token and html_value:
            node = {
                **node,
                "type": "default",
                "tagName": node.get("tagName") or "div",
                "content": html_value,
                "components": [],
            }
            break

    if node_id in html_by_id and html_by_id[node_id]:
        node = {
            **node,
            "type": "default",
            "tagName": node.get("tagName") or "div",
            "content": html_by_id[node_id],
            "components": [],
        }

    # textnode holding a leftover token
    if node.get("type") == "textnode" and isinstance(node.get("content"), str):
        for key, html_value in (
            ("line_items_html", tokens.get("line_items_html") or ""),
            ("service_lines_html", tokens.get("service_lines_html") or ""),
        ):
            if node.get("content") == f"{{{{{key}}}}}" and html_value:
                node = {
                    "type": "default",
                    "tagName": "div",
                    "content": html_value,
                    "components": [],
                }
                break

    return {k: _force_quote_html_nodes(v, tokens) for k, v in node.items()}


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
        return f"${format_money(value)}"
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
