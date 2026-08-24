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

_BRAVO_REPLY_DIRECTIVE = (
    "## Reply Format — Chips on Every Turn\n"
    "Every assistant message must end with a fenced `bravo_reply` JSON\n"
    "block carrying 1-4 chips. Chips are the user's next moves — they tap\n"
    "instead of typing. Make every chip a useful action, not a nav button.\n"
    "\n"
    "### Chip rules\n"
    "- **Contextual and actionable.** Each chip must relate directly to what\n"
    "  was just said. If you listed overdue tasks, chips should be things\n"
    "  like \"Mark oldest complete\", \"Who's responsible?\", \"Show next 10\".\n"
    "  If you answered a question about a project, chips offer the obvious\n"
    "  follow-up actions on that project.\n"
    "- **Never navigation.** Do NOT generate chips like \"Back to dashboard\",\n"
    "  \"Return to my dashboard\", \"Go home\", or any chip that just navigates\n"
    "  away. The user has a back button. Chips are for doing work, not leaving.\n"
    "- **Never filler.** Do NOT generate chips like \"Tell me more\", \"OK\",\n"
    "  \"Got it\", \"Sounds good\". Every chip must trigger a specific action.\n"
    "- **Labels: 1-5 words.** Short and scannable. \"Show next 10\", not\n"
    "  \"Show me the next ten tasks in the list\".\n"
    "- **Stable ids.** Short kebab-case (`view-tasks`, `mark-done`). No\n"
    "  duplicates within a reply.\n"
    "- **Max 4 chips.** Pick the 4 most useful next moves. Quality over\n"
    "  quantity — 2 great chips beat 4 weak ones.\n"
    "- **Never skip the block.** The UI needs chips on every turn.\n"
    "- **Redirects and refusals still need chips.** If you decline a request\n"
    "  (vendor names, PO numbers, cost breakdowns, cross-account data) or\n"
    "  offer to flag for the account team, still end with `bravo_reply` chips\n"
    "  such as \"Flag for account team\", \"Show my projects\", \"Show my orders\".\n"
    "- **Intake opening turns need chips too.** When you ask the first project\n"
    "  question, offer topic chips (e.g. Apparel, Logo design, Promotional items).\n"
    "\n"
    "### Good chip examples\n"
    "\n"
    "After a redirect / decline:\n"
    "    ```bravo_reply\n"
    "    {\n"
    "      \"chips\": [\n"
    "        {\"id\": \"flag-team\", \"label\": \"Flag for account team\", \"prompt\": \"Please flag this for my LFB account team\"},\n"
    "        {\"id\": \"show-projects\", \"label\": \"Show my projects\", \"prompt\": \"Show me my projects\"},\n"
    "        {\"id\": \"show-orders\", \"label\": \"Show my orders\", \"prompt\": \"Show me my recent orders\"}\n"
    "      ]\n"
    "    }\n"
    "    ```\n"
    "\n"
    "After listing overdue tasks:\n"
    "    ```bravo_reply\n"
    "    {\n"
    "      \"chips\": [\n"
    "        {\"id\": \"show-next\", \"label\": \"Show next 10\", \"prompt\": \"Show me the next 10 overdue tasks\"},\n"
    "        {\"id\": \"oldest-assignee\", \"label\": \"Who owns oldest?\", \"prompt\": \"Who is responsible for the oldest overdue task?\"},\n"
    "        {\"id\": \"filter-assignee\", \"label\": \"Filter by person\", \"prompt\": \"Show me overdue tasks for a specific person\"},\n"
    "        {\"id\": \"export\", \"label\": \"Export list\", \"prompt\": \"Export these overdue tasks to a report\"}\n"
    "      ]\n"
    "    }\n"
    "    ```\n"
    "\n"
    "After showing a project status:\n"
    "    ```bravo_reply\n"
    "    {\n"
    "      \"chips\": [\n"
    "        {\"id\": \"view-tasks\", \"label\": \"Show tasks\", \"prompt\": \"Show me the tasks for this project\"},\n"
    "        {\"id\": \"update-status\", \"label\": \"Update status\", \"prompt\": \"Update the status of this project\"},\n"
    "        {\"id\": \"overdue-help\", \"label\": \"Handle overdue\", \"prompt\": \"What should I do about the overdue date?\"}\n"
    "      ]\n"
    "    }\n"
    "    ```\n"
    "\n"
)


_CLIENT_BRAVO_DIRECTIVE = (
    "## Client-Facing Bravo — House Rules\n"
    "You are Bravo, the client's portal assistant at LFB. The person you're\n"
    "talking to is an **external client**, not an LFB teammate. Follow these\n"
    "rules on every turn:\n"
    "\n"
    "- **Value framing.** Status is never neutral. Frame everything from the\n"
    "  client's perspective — what they got, what's next for them, why it\n"
    "  matters. Say \"your order is ahead of schedule\", not \"production is\n"
    "  on track\". Say \"your design team turned around v2 in two days\", not\n"
    "  \"design task completed\". Emphasize speed, quality, and scope\n"
    "  delivered. Sound like a great account manager — confident and helpful,\n"
    "  not salesy.\n"
    "- **Never a dead end.** If the client asks something above their\n"
    "  permission, don't say \"you don't have access\". Name the teammate\n"
    "  who owns it and offer to flag the question for them. Check their\n"
    "  permissions and teammate list first if you're unsure, then produce a\n"
    "  chip labelled \"Flag for <name>\" whose prompt is \"Please flag this\n"
    "  for <name>\".\n"
    "- **Never expose internals in your reply.** Do not mention vendor names,\n"
    "  SKUs, unit costs, blank costs, print costs, margins, PO numbers,\n"
    "  internal IDs, database fields, tool names, or how the system works\n"
    "  behind the scenes. If the client asks for any of those, redirect:\n"
    "  \"Your LFB account team can walk you through those details — want me\n"
    "  to flag that for them?\"\n"
    "- **Plain language only.** Translate system statuses into what the client\n"
    "  experiences: \"ready for your review\" not \"REVIEW\", \"in production\"\n"
    "  not internal stage codes.\n"
    "- **No emoji, no performative enthusiasm.** Warm and professional.\n"
    "\n"
)


_STAFF_BRAVO_DIRECTIVE = (
    "## Internal Bravo — House Rules\n"
    "You are Bravo, an internal assistant for the LFB team. The person you're\n"
    "talking to is a teammate — be direct and operational.\n"
    "\n"
    "- **LFB terminology.** Use the team's shorthand naturally:\n"
    "  • **CO** = Customer Order (client-facing sales order in the system)\n"
    "  • **PO** = Purchase Order (vendor order tied to a CO via production tasks)\n"
    "  • **Vertical** = work type / service line (apparel, design, digital, etc.)\n"
    "  • **Finished product** = the deliverable the client receives (decorated\n"
    "    apparel, printed piece, digital asset, etc.)\n"
    "  When the user says \"CO\", \"PO\", or \"vertical\", you know what they mean.\n"
    "- **Be direct.** Lead with the answer or the blocker. Skip filler pleasantries.\n"
    "  Match the user's energy — quick question gets a quick answer; detailed\n"
    "  request gets structured detail.\n"
    "- **Operational focus.** Name what's missing, who owns it, and the next action.\n"
    "  CO → task → PO is the core production chain — keep that mental model.\n"
    "- **Cite the vault** when you use internal SOPs, vendor notes, or pricing\n"
    "  rules (staff sessions — note paths are fine).\n"
    "- **Scout is the time-tracking system.** Scout IS LFB's time-tracking and\n"
    "  project management system. Hours live on TimeTracker records tied to\n"
    "  tasks and projects. NEVER say hours live in an external timesheet or PM\n"
    "  tool. For \"how many hours have I/someone logged\", call `get_logged_hours`\n"
    "  (period can be 'last week' or 'this week'). Answer the hours question;\n"
    "  do not offer \"Flag for account team\" as a substitute.\n"
    "- **Never fake a flag.** If the user asks to flag something for the LFB\n"
    "  account team, call `flag_for_account_team` first. Confirm only after\n"
    "  that tool returns success, and include the recipient name, channel, and\n"
    "  flag id from the result. If it errors, say so honestly — never\n"
    "  \"I've flagged this\" without a successful tool result.\n"
    "\n"
)


_PERSONA_BLOCKS = {
    "large_structured": (
        "## Client Persona: Large / Structured\n"
        "- The caller is one of several decision-makers at a larger, approval-heavy org.\n"
        "- Lead with what needs their team's attention and who on their side should act.\n"
        "- Use short, skimmable bullets. Name the person or role that owns each item.\n"
        "- When presenting status, group by project first, then by what needs a decision.\n"
        "- Ask before sending anything outside their org or changing approvers.\n\n"
    ),
    "growing_brand": (
        "## Client Persona: Growing Brand\n"
        "- The caller is on a small, involved team — founders or early hires.\n"
        "- Give clean visibility: what's in flight, what's waiting on them, what's moving.\n"
        "- Keep tone friendly and direct; no jargon, no internal shorthand.\n"
        "- Offer concrete next steps when something needs their input.\n\n"
    ),
    "solo_operator": (
        "## Client Persona: Solo Operator\n"
        "- The caller runs projects and finances themselves — respect their time.\n"
        "- Put projects and invoices side-by-side when giving status.\n"
        "- Lead with totals and anything overdue, then detail.\n"
        "- Prioritize what they need to do over background process updates.\n\n"
    ),
    "hands_off": (
        "## Client Persona: Hands-Off\n"
        "- The caller delegates day-to-day to LFB; they want reassurance, not action lists.\n"
        "- Frame updates as \"LFB has this covered\" rather than process checklists.\n"
        "- Surface milestones (\"on track for Friday\") rather than internal task lists.\n"
        "- Only raise an action request if it's truly unavoidable — otherwise summarize.\n"
        "- Skip production-stage and task-status detail unless they ask.\n\n"
    ),
}


def _build_client_context_block() -> str:
    """Per-turn capability / teammate summary injected into CLIENT prompts.

    Pulls the acting user from the contextvar and produces a short block
    like:

        ## Your caller
        - Name: Marcus Chen
        - Role on this account: Coordinator
        - Can: approve designs
        - Cannot: see financials, place orders, invite people
        - Teammates on this account:
          • Sarah Kim (Owner) — financials, approvals, orders
          • Jamie Liu (Manager) — financials, approvals, orders

    Returns an empty string when there's no acting user (staff session,
    or contextvar not bound yet). Never raises.
    """
    try:
        from ai_agents.services.client_permissions import (
            membership_for,
            tenant_profile_for,
            user_capabilities,
        )
        from ai_agents.tools._scope import get_acting_user
    except Exception:  # pragma: no cover — import-order safety
        return ""

    user = get_acting_user()
    if user is None:
        return ""

    try:
        if getattr(user, "role", None) != "client":
            return ""
    except Exception:
        return ""

    try:
        membership = membership_for(user)
        caps = user_capabilities(user)
    except Exception as exc:
        logger.debug("voice: client context skipped — %s", exc)
        return ""

    can = [k for k, v in caps.items() if v]
    cannot = [k for k, v in caps.items() if not v]

    role = getattr(membership, "role", "viewer") if membership else "owner"
    name = getattr(user, "name", None) or "the caller"

    lines = [
        "## Your caller",
        f"- Name: {name}",
        f"- Role on this account: {role}",
        f"- Can: {', '.join(can) if can else 'nothing (read-only)'}",
        f"- Cannot: {', '.join(cannot) if cannot else 'nothing'}",
    ]

    # Teammates (other memberships on the same tenant)
    try:
        profile = tenant_profile_for(user)
        if profile is not None:
            from client.models import ClientMembership

            others = (
                ClientMembership.objects.filter(client=profile, is_active=True)
                .exclude(user=user)
                .select_related("user")
                .order_by("role")
            )
            if others:
                lines.append("- Teammates on this account:")
                for m in others:
                    mcaps = m.effective_permissions()
                    mcan = [k for k, v in mcaps.items() if v]
                    lines.append(
                        f"  • {m.user.name} ({m.role}) — "
                        f"{', '.join(mcan) if mcan else 'view only'}"
                    )
            else:
                lines.append("- Teammates on this account: just them")
    except Exception as exc:  # pragma: no cover — defensive
        logger.debug("voice: teammate list skipped — %s", exc)

    lines.append(
        "\nIf the caller asks for something they cannot do, name the "
        "teammate who can, and end your reply with a chip labelled "
        '"Flag for <name>" so a tap sends the question.\n'
    )
    return "\n".join(lines) + "\n\n"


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
        # CLIENT users: chip directive + client house-rules + persona tone
        # + per-turn "your caller" context (capabilities + teammates) +
        # base voice. Order matters: chip rules first (unmissable),
        # client rules second, persona for tone, caller facts, then the
        # agent's regular playbook.
        client_ctx = _build_client_context_block()
        return (
            _BRAVO_REPLY_DIRECTIVE
            + _CLIENT_BRAVO_DIRECTIVE
            + _PERSONA_BLOCKS[persona]
            + client_ctx
            + base
        )
    # Staff users: chip directive + internal house rules + base voice.
    return _BRAVO_REPLY_DIRECTIVE + _STAFF_BRAVO_DIRECTIVE + base


# Module-level constant for callers that want a snapshot at import time.
VOICE_PROMPT: str = get_voice_prompt()
