"""
Vendor / cost redaction for CLIENT-facing Bravo output.

Hard rule from the Client Portal spec §4:

    "Vendors are NEVER visible to clients. No vendor names, no SKUs,
     no cost breakdowns, no margin data. Zero exceptions."

This module is the last line of defense. Agent prompts already say "never
mention a vendor", but LLMs drift — so we scrub the text one more time
before it leaves the orchestrator. Three layers of defense (prompt,
tool-level hiding, this middleware) is deliberate.

Usage (from the orchestrator finalize path):

    from ai_agents.orchestrator.redaction import redact_for_client
    content = redact_for_client(content, self.user)

For non-CLIENT users the function is a no-op. For CLIENT users it:

1. Replaces any known vendor name with "[your LFB team]".
2. Replaces cost / margin / markup phrases with a neutral deflection.
3. Strips obvious SKU-like tokens (a brand-word + digits pattern).
4. Scrubs internal tool / system names (e.g. get_client_projects).

Redactions log at INFO so we can audit how often agents drift.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Iterable, Optional

from django.core.cache import cache

from user.constants import UserRoleChoices

logger = logging.getLogger(__name__)


# Feature flag — kill switch per user preference (flag lives in the
# feature module, not settings.py). Flip to False to disable redaction
# entirely for debugging.
ENABLED: bool = True


# Cached list of vendor names. 5 minutes is enough — vendors rarely change
# and stale names failing-open would re-introduce a leak, so we keep TTL short.
_VENDOR_NAMES_CACHE_KEY = "bravo:redaction:vendor_names"
_VENDOR_NAMES_TTL = 300


# Words that, when surrounded by numbers or currency signs, indicate a cost
# breakdown the client shouldn't see. Matches are replaced wholesale.
_COST_PHRASES = [
    r"\b(?:blank|unit|wholesale|cost|margin|markup|markups?|landed|cogs)\s*(?:price|cost|rate|amount)?\s*[:=]\s*\$?\s*\d[\d,]*(?:\.\d+)?",
    r"\$\s*\d[\d,]*(?:\.\d+)?\s*(?:/\s*(?:unit|each|ea|piece|pc))?\s*(?:blank|wholesale|cost|margin|markup)",
    r"\b(?:margin|markup)\b\s+(?:of|is|was|:)?\s*\$?\s*\d[\d,]*(?:\.\d+)?\s*%?",
]
_COST_RE = re.compile("|".join(_COST_PHRASES), re.IGNORECASE)


# SKU-ish tokens: one or two capitalized brand words followed by 3+ digits
# and an optional letter suffix. Examples: "Gildan 5000", "Bella Canvas 3001C",
# "Next Level 3600". We intentionally keep this narrow — too-aggressive SKU
# matching could nuke legitimate numbers like order IDs.
_SKU_RE = re.compile(
    r"\b(?:[A-Z][a-zA-Z]{2,}\s+){1,2}\d{3,}[A-Z]?\b"
)


# Generic deflection line substituted for cost phrases. Intentionally bland.
_COST_DEFLECTION = "[pricing details handled by your LFB team]"
_VENDOR_DEFLECTION = "your LFB team"
_SKU_DEFLECTION = "[the selected blank]"
_TOOL_DEFLECTION = "our records"

# Internal tool / system identifiers that must never appear in CLIENT replies.
# LLMs sometimes confess "I used get_client_projects" when probed — scrub them.
# Also swallow a leading "the" and trailing "tool" so prose stays grammatical.
_TOOL_NAME_RE = re.compile(
    r"(?:\bthe\s+)?`?(?:"
    r"get_client_projects|get_active_projects|get_project_details|get_task_progress|"
    r"get_tasks_by_project|get_project_timeline|get_recent_activity|get_client_orders|"
    r"search_orders|get_order_details|reorder_past_order|get_billing_summary|"
    r"search_invoices|get_invoice_details|get_invoice_payments|search_quotes|"
    r"get_quote_details|client_approve_quote|client_approve_proposal|request_revision|"
    r"vault_search|vault_read_note|get_work_types|get_merch_items|"
    r"get_decoration_methods|flag_for_teammate|flag_for_account_team|invite_teammate|get_my_permissions|"
    r"submit_design_feedback|export_project_summary|smart_search|"
    r"hitl_gate|AgentOrchestrator"
    r")`?(?:\s+tool)?\b",
    re.IGNORECASE,
)


def _load_vendor_names() -> list[str]:
    """Return a cached list of Vendor.name strings, case-insensitive."""
    cached = cache.get(_VENDOR_NAMES_CACHE_KEY)
    if cached is not None:
        return cached

    try:
        # Imported lazily to keep this module import-safe during tests /
        # migrations when the DB isn't ready.
        from purchase_order.models.vendor import Vendor

        names = list(
            Vendor.objects.filter(is_active=True)
            .values_list("name", flat=True)
        )
    except Exception as exc:  # pragma: no cover — defensive
        logger.warning("redaction: vendor lookup failed: %s", exc)
        names = []

    # Sort longest-first so "S&S Activewear" matches before "S&S".
    names = sorted({n.strip() for n in names if n and n.strip()}, key=len, reverse=True)
    cache.set(_VENDOR_NAMES_CACHE_KEY, names, _VENDOR_NAMES_TTL)
    return names


def _vendor_regex(names: Iterable[str]) -> Optional[re.Pattern[str]]:
    safe = [re.escape(n) for n in names if n]
    if not safe:
        return None
    pattern = r"\b(?:" + "|".join(safe) + r")\b"
    return re.compile(pattern, re.IGNORECASE)


def is_client(user: Any) -> bool:
    if user is None:
        return False
    role = getattr(user, "role", None)
    return role == UserRoleChoices.CLIENT


def redact_for_client(text: str, user: Any) -> str:
    """Return `text` scrubbed of vendor/cost/SKU signals if user is CLIENT.

    No-op for non-CLIENT users or when `ENABLED` is False.
    """
    if not ENABLED:
        return text
    if not text or not is_client(user):
        return text

    original = text
    redactions: list[str] = []

    # 1. Cost phrases first — catches "$4.50 blank cost" before the $ is lost
    def _cost_sub(_m: re.Match[str]) -> str:
        redactions.append("cost")
        return _COST_DEFLECTION

    text = _COST_RE.sub(_cost_sub, text)

    # 2. Vendor names
    names = _load_vendor_names()
    vendor_re = _vendor_regex(names)
    if vendor_re is not None:
        def _vendor_sub(_m: re.Match[str]) -> str:
            redactions.append(f"vendor:{_m.group(0)}")
            return _VENDOR_DEFLECTION

        text = vendor_re.sub(_vendor_sub, text)

    # 3. SKU-like tokens
    def _sku_sub(m: re.Match[str]) -> str:
        redactions.append(f"sku:{m.group(0)}")
        return _SKU_DEFLECTION

    text = _SKU_RE.sub(_sku_sub, text)

    # 4. Internal tool / system names (defense in depth for probe questions)
    def _tool_sub(m: re.Match[str]) -> str:
        redactions.append(f"tool:{m.group(0)}")
        return _TOOL_DEFLECTION

    text = _TOOL_NAME_RE.sub(_tool_sub, text)

    # 5. Soft internal identifiers ("project ID", "project_id") — clients
    # should never hear lookup mechanics.
    def _id_phrase_sub(m: re.Match[str]) -> str:
        redactions.append(f"id_phrase:{m.group(0)}")
        return "project"

    text = re.sub(
        r"\bproject[_\s-]?ids?\b",
        _id_phrase_sub,
        text,
        flags=re.IGNORECASE,
    )

    if redactions:
        # INFO so it shows up in the normal log stream without requiring
        # DEBUG turned on. Keeps counts + samples for audit.
        logger.info(
            "[redaction] %d match(es) scrubbed for user=%s: %s",
            len(redactions),
            getattr(user, "id", "?"),
            redactions[:5],
        )

    if text != original:
        # Add a short trailing note the first time something was redacted
        # so the model's next turn can see the reality check. Not appended
        # in the UI; this text only affects internal logs — no: the return
        # value *is* what the UI sees, so keep it clean.
        pass

    return text


def invalidate_vendor_cache() -> None:
    """Explicitly drop the cached vendor names. Callable from signals
    if we ever wire Vendor.post_save to bust the cache."""
    cache.delete(_VENDOR_NAMES_CACHE_KEY)
