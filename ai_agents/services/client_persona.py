"""
Client persona detection — heuristic, no schema changes.

Given a CLIENT-role user, classifies them into one of four personas and
returns the label plus the signals used. Bravo uses the persona to shape
tone, pre-loaded chip suggestions, and what it surfaces first.

Personas (from `docs/bravo/CLIENT_PORTAL_ANALYSIS.md`):

    large_structured  — 3+ active people, lots of open projects, approval
                         heavy. Bravo surfaces "what's blocked, who needs
                         to act."
    growing_brand      — small team, actively engaged. Bravo gives clean
                         visibility into what's in flight. (Default when
                         signals are ambiguous.)
    solo_operator      — one person doing everything; projects + invoices
                         side by side.
    hands_off          — one (often senior) contact, fully delegated.
                         Bravo shifts to reassuring status updates, not
                         action requests.

Detection is deliberately permissive and stable: it is meant to pick a
reasonable default, not guarantee accuracy. Thresholds are first-pass —
tune once real portal traffic arrives. Never saves a persona to the DB,
so there's nothing to migrate if we change the rules.

Redis-cached for 1h per user.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Optional

from django.core.cache import cache
from django.utils import timezone

from user.constants import UserRoleChoices

logger = logging.getLogger(__name__)


CACHE_PREFIX = "bravo:persona:"
CACHE_TTL_SEC = 60 * 60  # 1h


# ---------------------------------------------------------------------------
# Persona constants (strings match what voice / chips code checks for)
# ---------------------------------------------------------------------------

PERSONA_LARGE_STRUCTURED = "large_structured"
PERSONA_GROWING_BRAND = "growing_brand"
PERSONA_SOLO_OPERATOR = "solo_operator"
PERSONA_HANDS_OFF = "hands_off"

ALL_PERSONAS = (
    PERSONA_LARGE_STRUCTURED,
    PERSONA_GROWING_BRAND,
    PERSONA_SOLO_OPERATOR,
    PERSONA_HANDS_OFF,
)


# ---------------------------------------------------------------------------
# Signals the heuristic reads
# ---------------------------------------------------------------------------


@dataclass
class PersonaSignals:
    """Raw inputs to the persona classifier. Useful to log and to tune."""

    active_user_count: int = 0  # users under the same ClientProfile/company
    projects_90d: int = 0       # projects created or updated in last 90d
    active_projects: int = 0    # non-terminal statuses
    total_projects: int = 0
    opens_own_approvals: bool = False  # has the client ever approved a proposal themselves
    monthly_invoice_count_3mo: int = 0

    # Derived convenience flags
    def is_empty(self) -> bool:
        return (
            self.active_user_count == 0
            and self.projects_90d == 0
            and self.total_projects == 0
        )


@dataclass
class PersonaResult:
    persona: str
    reason: str = ""  # short why-string — handy for logs + chips copy
    signals: PersonaSignals = field(default_factory=PersonaSignals)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def detect_persona(user, *, force_refresh: bool = False) -> PersonaResult:
    """Return the persona for a CLIENT user.

    For non-CLIENT users, returns `growing_brand` (the safe default) — but
    callers should typically skip persona detection for non-CLIENTs.

    Caches by user_id for `CACHE_TTL_SEC` to avoid hammering the DB.
    """
    if user is None or not hasattr(user, "id"):
        return PersonaResult(
            persona=PERSONA_GROWING_BRAND,
            reason="no user",
            signals=PersonaSignals(),
        )

    if getattr(user, "role", None) != UserRoleChoices.CLIENT:
        return PersonaResult(
            persona=PERSONA_GROWING_BRAND,
            reason="non-client caller",
            signals=PersonaSignals(),
        )

    cache_key = f"{CACHE_PREFIX}{user.id}"
    if not force_refresh:
        cached = cache.get(cache_key)
        if cached:
            try:
                return PersonaResult(
                    persona=cached["persona"],
                    reason=cached.get("reason", ""),
                    signals=PersonaSignals(**cached.get("signals", {})),
                )
            except Exception:
                pass  # fall through to recompute

    signals = _gather_signals(user)
    result = _classify(signals)

    try:
        cache.set(
            cache_key,
            {
                "persona": result.persona,
                "reason": result.reason,
                "signals": signals.__dict__,
            },
            CACHE_TTL_SEC,
        )
    except Exception as exc:  # pragma: no cover — cache failures shouldn't break
        logger.warning("persona cache set failed for user %s: %s", user.id, exc)

    return result


def invalidate_persona_cache(user_id: int) -> None:
    """Clear the cached persona for a user (e.g. when their team grows)."""
    try:
        cache.delete(f"{CACHE_PREFIX}{user_id}")
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Signal gathering (all read-only; defensive against missing relations)
# ---------------------------------------------------------------------------


def _gather_signals(user) -> PersonaSignals:
    from project.models import Project
    from project.constants import ProjectStatusChoices

    sig = PersonaSignals()

    # --- Active people ---
    # A "team" here is anyone sharing the same ClientProfile as the user.
    # If the user has no profile (small/older accounts), the team is just them.
    try:
        profile = getattr(user, "client_profile", None)
        if profile is not None:
            from user.models import User

            sig.active_user_count = (
                User.objects.filter(
                    client_profile=profile,
                    is_active=True,
                    role=UserRoleChoices.CLIENT,
                ).count()
            )
        else:
            sig.active_user_count = 1
    except Exception as exc:
        logger.debug("persona: team count failed for %s: %s", user.id, exc)
        sig.active_user_count = 1

    # --- Project counts ---
    try:
        projects = Project.objects.filter(client=user)
        sig.total_projects = projects.count()
        sig.active_projects = projects.exclude(
            status__in=[
                ProjectStatusChoices.COMPLETED,
                ProjectStatusChoices.CANCELLED,
                ProjectStatusChoices.ARCHIVED,
            ]
        ).count()
        cutoff = timezone.now() - timedelta(days=90)
        sig.projects_90d = projects.filter(created_at__gte=cutoff).count()
    except Exception as exc:
        logger.debug("persona: project counts failed for %s: %s", user.id, exc)

    # --- Invoice cadence (monthly recurring ≈ hands-off delegation signal) ---
    try:
        from billing.models import Invoice

        three_mo_cutoff = timezone.now() - timedelta(days=90)
        sig.monthly_invoice_count_3mo = (
            Invoice.objects.filter(client=user, bill_date__gte=three_mo_cutoff).count()
        )
    except Exception as exc:
        logger.debug("persona: invoice count failed for %s: %s", user.id, exc)

    return sig


# ---------------------------------------------------------------------------
# Classifier (the heuristic — tweak here, not anywhere else)
# ---------------------------------------------------------------------------


def _classify(signals: PersonaSignals) -> PersonaResult:
    if signals.is_empty():
        return PersonaResult(
            persona=PERSONA_GROWING_BRAND,
            reason="no signals yet — default",
            signals=signals,
        )

    # Large & structured: multiple active people AND a live pipeline.
    if signals.active_user_count >= 3 and signals.active_projects >= 2:
        return PersonaResult(
            persona=PERSONA_LARGE_STRUCTURED,
            reason=(
                f"{signals.active_user_count} active people, "
                f"{signals.active_projects} active projects"
            ),
            signals=signals,
        )

    # Hands-off: lone contact + steady recurring billing + very little recent
    # project activity. They're consumers of deliverables, not drivers.
    if (
        signals.active_user_count <= 1
        and signals.monthly_invoice_count_3mo >= 2
        and signals.projects_90d <= 1
    ):
        return PersonaResult(
            persona=PERSONA_HANDS_OFF,
            reason=(
                "solo contact on a recurring retainer; "
                f"{signals.monthly_invoice_count_3mo} invoices in 90d"
            ),
            signals=signals,
        )

    # Solo operator: one person, actively running projects/orders.
    if signals.active_user_count <= 1 and signals.active_projects >= 1:
        return PersonaResult(
            persona=PERSONA_SOLO_OPERATOR,
            reason=f"single contact driving {signals.active_projects} active projects",
            signals=signals,
        )

    # Growing brand: default middle case — small team, actively engaged.
    return PersonaResult(
        persona=PERSONA_GROWING_BRAND,
        reason=(
            f"{signals.active_user_count} on team, "
            f"{signals.active_projects} active"
        ),
        signals=signals,
    )
