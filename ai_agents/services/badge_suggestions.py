"""
Proactive badge suggestion service.

When an assistant turn is naturally concluding (agent finished, not asking
another question, no interactive UI pending), this service checks whether
the current session ``focus`` object has open badges owned by the current
user, and builds a short "by the way..." nudge to append to the response.

Used by ``AgentOrchestrator._finalize_response`` in
``ai_agents/orchestrator/engine.py``.

Toggles live at the top of this module (see :data:`ENABLED`) — per
project policy, feature-scoped toggles stay with the feature code rather
than landing in ``app/settings.py``.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Optional

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Tunables (module-level, not in app/settings.py)
# ---------------------------------------------------------------------------

# Master kill-switch. Flip to False to disable proactive nudges without
# touching anything else.
ENABLED: bool = True

# Max badges shown inside a single nudge block.
MAX_BADGES_IN_NUDGE: int = 3

# Max nudges we'll emit across a single chat session (hard cap so we
# never spam the same user repeatedly).
MAX_NUDGES_PER_SESSION: int = 3

# Minimum assistant-content length before we bother nudging — avoids
# appending to tiny "OK" / "Got it." acknowledgements.
MIN_CONTENT_LEN: int = 10

# Priority order when multiple focus objects are set — most specific wins.
# Task/bill/PO are more specific than the parent project, so we'd rather
# surface badges on the narrower object.
FOCUS_PRIORITY: tuple[str, ...] = (
    "task",
    "bill",
    "purchase_order",
    "order",
    "project",
)

# Focus-key -> (app_label, model_name, human label). Keeps the ContentType
# lookup explicit — Django has two models named "order" (client.Order and
# purchase_order.Order), so we always qualify with app_label.
_FOCUS_MODEL_MAP: dict[str, tuple[str, str, str]] = {
    "project": ("project", "project", "project"),
    "task": ("project", "task", "task"),
    "order": ("client", "order", "client order"),
    "purchase_order": ("purchase_order", "order", "purchase order"),
    "bill": ("billing", "bill", "invoice"),
    # Spec rules cover these object types too — agents nudge when the
    # session focus is one of them.
    "quote": ("quoting", "quote", "quote"),
    "shipment": ("client", "shipment", "shipment"),
    "product": ("inventory", "product", "product"),
    "vendor": ("purchase_order", "vendor", "vendor"),
}

# Visual sort priority inside the nudge — blocking first, info last.
_TYPE_SORT: dict[str, int] = {
    "blocking": 0,
    "warning": 1,
    "bravo": 2,
    "info": 3,
}

_TYPE_ICON: dict[str, str] = {
    "blocking": "🛑",
    "warning": "⚠️",
    "bravo": "🤖",
    "info": "ℹ️",
}


@dataclass
class BadgeNudge:
    """Outcome of :func:`build_nudge`."""

    text: str
    badge_ids: list[int]
    # Stable dedup key, e.g. ``"project:42"``. Caller stores this so we
    # never nudge the same (user, object) pair about the same badges twice.
    focus_key: str


# ---------------------------------------------------------------------------
# Entry points
# ---------------------------------------------------------------------------


def should_attempt_nudge(content: str, has_pending_interactive: bool) -> bool:
    """Cheap pre-checks — no DB access. Call before :func:`build_nudge`.

    Returns False when:
      - the master kill-switch is off,
      - the consumer already has a pending interactive payload
        (email list / data table — would be confusing to chain),
      - the content is too short to be a real conclusion,
      - the content ends with a question (agent is mid-flow, do not interrupt).
    """
    if not ENABLED:
        return False
    if has_pending_interactive:
        return False
    if not content:
        return False
    stripped = content.strip()
    if len(stripped) < MIN_CONTENT_LEN:
        return False
    if stripped.rstrip().endswith("?"):
        return False
    return True


def build_nudge(
    user: Any,
    focus: dict,
    agent_context: dict,
) -> Optional[BadgeNudge]:
    """Query open badges for the current ``focus`` object + user and build
    the nudge text. Returns ``None`` when there's nothing appropriate to
    surface.

    Pure-sync DB access; caller is expected to wrap in
    ``sync_to_async`` from the orchestrator.
    """
    if user is None or not getattr(user, "id", None):
        return None

    picked = _pick_focus_object(focus or {})
    if not picked:
        return None
    focus_key, focus_entry = picked

    model_info = _FOCUS_MODEL_MAP.get(focus_key)
    if not model_info:
        return None
    app_label, model_name, display_name = model_info

    # Session-wide hard cap.
    nudges_so_far = _int_or_zero(agent_context.get("badge_nudges_total"))
    if nudges_so_far >= MAX_NUDGES_PER_SESSION:
        return None

    # Per-object dedup: the IDs we've already nudged for THIS object in
    # THIS session. Resolving a badge removes it from the query anyway,
    # but this also avoids re-listing still-open badges the user chose to
    # ignore during the same session.
    nudges_map: dict = agent_context.get("badge_nudges") or {}
    focus_id = focus_entry["id"]
    dedup_key = f"{focus_key}:{focus_id}"
    already_nudged: list[int] = list(nudges_map.get(dedup_key) or [])

    try:
        from django.contrib.contenttypes.models import ContentType

        from ai_agents.models import Badge

        ct = ContentType.objects.get(app_label=app_label, model=model_name)
    except Exception as exc:
        # ContentType.DoesNotExist or import problem — never surface; just
        # skip the nudge. Badges are a "nice to have" on top of the
        # normal response.
        logger.debug("badge-suggest: ContentType lookup failed: %s", exc)
        return None

    qs = Badge.objects.filter(
        content_type=ct,
        object_id=focus_id,
        owner_id=user.id,
        resolved_at__isnull=True,
    ).exclude(id__in=already_nudged)

    badges = list(qs)
    if not badges:
        return None

    badges.sort(key=lambda b: (_TYPE_SORT.get(b.badge_type, 99), -b.id))
    top = badges[: MAX_BADGES_IN_NUDGE]

    total_open = len(badges)
    label = _focus_label(focus_entry, display_name)
    text = _format_nudge_text(label, total_open, top)

    return BadgeNudge(
        text=text,
        badge_ids=[b.id for b in top],
        focus_key=dedup_key,
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _pick_focus_object(focus: dict) -> Optional[tuple[str, dict]]:
    """Return ``(focus_key, entry)`` of the highest-priority focus entry
    that has an ``id``. Entries without an id are ignored."""
    for key in FOCUS_PRIORITY:
        entry = focus.get(key)
        if isinstance(entry, dict) and entry.get("id"):
            return key, entry
    return None


def _focus_label(focus_entry: dict, display_name: str) -> str:
    name = focus_entry.get("name") or focus_entry.get("code")
    oid = focus_entry.get("id")
    if name:
        return f"{display_name} {name}".strip()
    return f"{display_name} #{oid}"


def _format_nudge_text(label: str, total_open: int, top: list) -> str:
    plural = "s" if total_open != 1 else ""
    lines: list[str] = [
        "",
        "---",
        "",
        f"📌 **You still have {total_open} open badge{plural} on this {label}:**",
    ]
    for i, b in enumerate(top, start=1):
        icon = _TYPE_ICON.get(b.badge_type, "•")
        desc = (b.description or "").strip().replace("\n", " ")
        if len(desc) > 90:
            desc = desc[:87] + "..."
        lines.append(f"{i}. {icon} {desc} *(badge #{b.id})*")
    remaining = total_open - len(top)
    if remaining > 0:
        lines.append(f"…and {remaining} more.")
    lines.append("")
    lines.append(
        'Say *"show badge options for N"* or *"resolve badge N"* to handle them now.'
    )
    return "\n".join(lines)


def _int_or_zero(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def record_nudge(agent_context: dict, nudge: BadgeNudge) -> dict:
    """Return an updated copy of ``agent_context`` with the nudge recorded.
    Caller persists the result via ``session_manager.update_metadata``.
    """
    nudges_map = dict(agent_context.get("badge_nudges") or {})
    existing = list(nudges_map.get(nudge.focus_key) or [])
    # De-dupe while preserving order so repeated records are idempotent.
    seen = set(existing)
    for bid in nudge.badge_ids:
        if bid not in seen:
            existing.append(bid)
            seen.add(bid)
    nudges_map[nudge.focus_key] = existing

    updated = dict(agent_context)
    updated["badge_nudges"] = nudges_map
    updated["badge_nudges_total"] = _int_or_zero(
        agent_context.get("badge_nudges_total")
    ) + 1
    return updated
