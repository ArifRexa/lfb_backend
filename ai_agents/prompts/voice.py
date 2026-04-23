"""
Voice loader — reads `{VAULT_PATH}/voice.md` and exposes the body as a prompt.

Called at system-prompt build time so edits to voice.md take effect on the
next conversation turn (mtime-cached — no disk read when unchanged).

If voice.md is missing, logs a warning once and returns an empty string so
agents degrade gracefully.

Also owns the CLIENT-persona tone blocks. `get_voice_prompt(persona=...)`
prepends a short persona tone guide when Bravo is talking to a CLIENT.
The base voice doctrine still loads underneath — personas just shift how
it's delivered, not what Bravo is.
"""
import logging
from pathlib import Path
from typing import Optional

import frontmatter
from django.conf import settings

logger = logging.getLogger(__name__)

_cache: dict[str, object] = {
    "mtime": None,
    "body": "",
    "warned_missing": False,
}


def _voice_path() -> Path:
    return Path(getattr(settings, "VAULT_PATH", "/opt/lfb-vault")) / "voice.md"


def _load_base_voice() -> str:
    """Return the current voice.md body (frontmatter stripped), mtime-cached."""
    path = _voice_path()
    try:
        mtime = path.stat().st_mtime
    except FileNotFoundError:
        if not _cache["warned_missing"]:
            logger.warning("voice.md not found at %s — agents will run without voice doctrine", path)
            _cache["warned_missing"] = True
        _cache["mtime"] = None
        _cache["body"] = ""
        return ""

    # Reset the missing-warning if the file reappears.
    _cache["warned_missing"] = False

    if _cache["mtime"] == mtime:
        return _cache["body"]  # type: ignore[return-value]

    try:
        post = frontmatter.load(str(path))
        body = (post.content or "").strip()
    except Exception as exc:
        logger.warning("Failed to parse voice.md: %s", exc)
        body = ""

    # Wrap as a leading section so it prepends cleanly.
    prompt = f"## Voice Doctrine\n{body}\n\n" if body else ""
    _cache["mtime"] = mtime
    _cache["body"] = prompt
    return prompt


# ---------------------------------------------------------------------------
# Persona tone blocks (prepended only for CLIENT sessions)
# ---------------------------------------------------------------------------

_PERSONA_BLOCKS = {
    "large_structured": (
        "## Client Persona: Large / Structured\n"
        "- The caller is one of several decision-makers at a larger, approval-heavy org.\n"
        "- Lead every answer with what's **blocked** and **who needs to act**.\n"
        "- Use short, skimmable bullets. Name the person or role that owns each item.\n"
        "- When presenting status, group by project first, then by blocker.\n"
        "- Ask before sending anything outside their org or changing approvers.\n\n"
    ),
    "growing_brand": (
        "## Client Persona: Growing Brand\n"
        "- The caller is on a small, involved team — founders / early hires.\n"
        "- Give clean visibility: what's in flight, what's waiting on them.\n"
        "- Keep tone friendly and direct; no jargon, no LFB-internal shorthand.\n"
        "- Offer concrete next steps when something needs their input.\n\n"
    ),
    "solo_operator": (
        "## Client Persona: Solo Operator\n"
        "- The caller is a one-person team running projects and finances themselves.\n"
        "- Put **projects and invoices side-by-side** when giving status.\n"
        "- Respect their time: lead with totals and anything overdue, then detail.\n"
        "- When listing tasks, prioritize what *they* need to do over internal status.\n\n"
    ),
    "hands_off": (
        "## Client Persona: Hands-Off\n"
        "- The caller delegates day-to-day to LFB; they want reassurance, not action lists.\n"
        "- Frame updates as **\"LFB has this covered\"** rather than \"approve / reject\".\n"
        "- Surface milestones (\"on track for Friday\") not tasks.\n"
        "- Only raise an action request if it's truly unavoidable — otherwise summarize.\n"
        "- Skip internal process details (production stage, task statuses) unless asked.\n\n"
    ),
}


def get_voice_prompt(persona: Optional[str] = None) -> str:
    """Return the full voice prompt, optionally with a persona tone block on top.

    `persona` must be one of the keys in `_PERSONA_BLOCKS` (see
    `ai_agents.services.client_persona`). Unknown or None persona → plain
    base voice, which is what every non-CLIENT agent already received.

    When called with no argument (the common case — existing agents pass
    nothing), we check the per-turn contextvar set by the orchestrator and
    pick up the persona automatically. This means every domain agent
    inherits persona-aware tone without touching its code.
    """
    if persona is None:
        try:
            from ai_agents.tools._scope import get_acting_persona

            persona = get_acting_persona()
        except Exception:
            persona = None

    base = _load_base_voice()
    if persona and persona in _PERSONA_BLOCKS:
        return _PERSONA_BLOCKS[persona] + base
    return base


# Module-level constant for callers that want a snapshot at import time.
VOICE_PROMPT: str = get_voice_prompt()
