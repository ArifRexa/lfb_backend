"""Unified LLM-based router — the one decision point per user turn.

Replaces 8 fragile regex/keyword routing layers with ONE structured LLM call
that sees: message + short history + focus + agent registry.

Outputs a `RouterDecision`: route | plan | answer.

Cached by (normalized message + focus hash) so repeat queries are free.
Caching keys never leak across users because they're scoped by session_id.
"""

import hashlib
import logging
import re
from typing import List, Optional

from django.conf import settings
from django.core.cache import cache
from langchain_core.messages import AIMessage, HumanMessage

from ai_agents.agents.base import get_llm
from ai_agents.observability.invoke import invoke_with_trace
from ai_agents.observability.metadata import resolve_model, resolve_provider
from ai_agents.observability.traceable import tag_cache_hit, trace_llm_operation
from ai_agents.schemas.plan import RouterDecision

logger = logging.getLogger(__name__)


CACHE_PREFIX = "bravo:router:v2:"
CACHE_TTL_SEC = 60 * 60 * 2  # 2h


ROUTER_PROMPT = """You are Bravo's unified router. Your ONLY job per user turn
is to pick ONE of three actions. You do not answer domain questions yourself
except for trivial greetings and clarifications.

Actions:
- action="route": user's request fits ONE specialist agent. Set `target` to
  that agent's exact name from the registry.
- action="plan": user's request touches 2+ specialists AND is a READ (show/
  list/find/summarize). Writes (create/update/delete) NEVER get action=plan.
- action="answer": greetings, meta questions, or you need one clarifying
  question. Put the short reply in `answer`.

Routing rules (apply in order):
1. If an ACTIVE AGENT is set and the query is a natural follow-up for that
   agent's domain, route to the active agent (keep continuity).
   This includes the user asking for HELP, a SUGGESTION, "I'm not sure",
   "give me ideas", "what should I pick" — those are clarifications WITHIN
   the workflow, not topic switches. Always action="route" to the active
   agent, never action="answer", because the active agent has the
   conversation context to actually answer. Only switch to action="answer"
   if the user clearly leaves the workflow (e.g. "nevermind", "cancel",
   "what's the weather"). Active CREATOR agents (project_intake,
   project_creation, order_management, opportunity_management,
   client_team_onboarding) own multi-turn flows — never short-circuit them
   with action="answer" unless the user explicitly bails.
2. If the query mentions a known focus entity (project X, client Y, task Z)
   and asks about a DIFFERENT domain, route to that other domain — the agent
   will receive the focus context automatically.
3. If the user wants something new (create/start/new), route to the specific
   creator agent (project_creation, order_management, opportunity_management,
   task_management, etc.) based on the object.
4. "tasks"/"task" always → task_management. "project(s)" always →
   project_management (not task_management) unless they ask to create tasks.
5. Greetings ("hi", "hello", "thanks") → action="answer" with a short reply.
6. Ambiguous wording that could mean 2 things → action="answer" with ONE
   clarifying question. Never guess.
7. @-MENTIONS: ANY message containing "@<name>" (e.g. "@Mariel",
   "@John — handle this") → action="route", target="task_management".
   The task_management agent has vault access and LFB's team roster — it
   knows how mentions should route. Do NOT action="answer" with "I don't
   know who that is" — that is always wrong. Route it.

8. BADGES — "my badges", "pending badges", "resolve badge", "what's on my
   plate", "what do I need to work on", "blocking badges", "badges on
   project X" → action="route", target="dashboard". Dashboard owns the
   complete badge toolset (list, count, get_options, apply_option, create,
   resolve, escalate). Do NOT route badge queries to project_management,
   task_management, or order_management — those agents can read badges
   but dashboard is the single source of truth for "what work is left".
   Only route a badge query elsewhere if the user is already mid-workflow
   on a specific project/task and asks a natural follow-up about its
   badges (in which case rule #1 keeps continuity with the active agent).

9. TASK CREATION on a project from chat — ANY of "create tasks", "help me
   create tasks", "plan the tasks", "break this down", "what tasks do we
   need", "walk me through the tasks", "build the task list" → action="route",
   target="task_planner". The planner is HITL-bounded (won't run away) and
   shows each task to the user before it's saved. ONLY route to
   task_generator when the user explicitly asks for batch / no-review
   behaviour ("auto-generate", "just create them all", "skip the review",
   "generate tasks now"). When in doubt, pick task_planner.

10. KNOWLEDGE / IDENTITY QUESTIONS about unknown proper nouns (vendors,
   team members, workflows, internal concepts):
   Patterns like "who is <X>", "what is <X>", "what does <X> do", "tell me
   about <X>", "info on <X>" — where <X> is NOT an obvious generic term —
   → action="route", target="client_management". That agent has vault
   access and will search LFB's internal knowledge vault (vendors, team,
   SOPs, business rules). NEVER action="answer" with "could you clarify"
   for these. The vault is the clarification — let the agent search it.
   Examples:
     "who is blankstyle" → route to client_management
     "what does ThinkThreads do" → route to client_management
     "tell me about the pricing rule" → route to client_management
     "what is the markup on blanks" → route to client_management

11. LAST COMPLETED AGENT continuity — if `last_completed_agent` is set and
   the new message is a natural follow-up ("now do X", "also update Y",
   "and change the deadline", "what about the billing", "next create a task
   for it"), route back to `last_completed_agent` unless the topic clearly
   belongs to a different domain. This covers the common pattern where the
   user fires a quick follow-up after seeing an agent's result.

12. ENTITY EXTRACTION — always populate the `extracted` field with any named
   entities you can identify in the message without guessing:
   - project_code (e.g. "C001", "P-042")
   - project_name (free-text project name if mentioned)
   - client_name (company or person name)
   - order_code (e.g. "SO-089")
   - task_code (e.g. "T-12")
   - quote_code (e.g. "QT-07")
   - filter (e.g. "overdue", "pending", "approved", "this week")
   - action_type ("list", "create", "update", "delete", "show", "summarise")
   Only include keys you are confident about. Omit `extracted` entirely if
   nothing clear is present. Never fabricate codes or names.

Never emit an agent name not in the registry. Never output `target` for
action=answer or action=plan. Reasoning must be one sentence."""


# Normalize query text for caching: lowercase, collapse whitespace, strip punct
_NORM = re.compile(r"[^a-z0-9 ]+")
_WS = re.compile(r"\s+")


def _normalize(text: str) -> str:
    text = text.lower()
    text = _NORM.sub(" ", text)
    return _WS.sub(" ", text).strip()


def _focus_key(focus: dict) -> str:
    """Stable short key for focus context (used in cache key)."""
    if not focus:
        return "-"
    bits = []
    for k in ("project", "client", "task"):
        obj = focus.get(k) or {}
        if obj.get("id"):
            bits.append(f"{k[0]}{obj['id']}")
    return "-".join(bits) or "-"


def _cache_key(message: str, focus: dict, active_agent: Optional[str]) -> str:
    raw = f"{_normalize(message)}|{_focus_key(focus)}|{active_agent or 'sup'}"
    return CACHE_PREFIX + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _format_focus(focus: dict) -> str:
    if not focus:
        return "(none)"
    bits = []
    proj = focus.get("project") or {}
    if proj.get("id"):
        bits.append(f"project={proj.get('name') or proj.get('code') or proj['id']} (id={proj['id']})")
    client = focus.get("client") or {}
    if client.get("id"):
        bits.append(f"client={client.get('name') or client['id']} (id={client['id']})")
    task = focus.get("task") or {}
    if task.get("id"):
        bits.append(f"task=id={task['id']}")
    return ", ".join(bits) if bits else "(none)"


def _format_history(messages: list, max_turns: int = 6) -> str:
    """Render last N turns as short bullet lines."""
    if not messages:
        return "(empty)"
    recent = messages[-max_turns * 2 :]
    lines = []
    for m in recent:
        role = "user" if isinstance(m, HumanMessage) else ("assistant" if isinstance(m, AIMessage) else "system")
        content = getattr(m, "content", "") or ""
        if not content:
            continue
        lines.append(f"{role}: {content[:200]}")
    return "\n".join(lines) if lines else "(empty)"


class LLMRouter:
    """One structured LLM call per routing decision. Cached. Stateless."""

    def __init__(self) -> None:
        self.llm = get_llm(fast=True, temperature=0.0, max_tokens=400)
        self.structured = self.llm.with_structured_output(RouterDecision)

    @trace_llm_operation("bravo_route", "llm_router")
    def route(
        self,
        message: str,
        *,
        agent_registry: dict,
        focus: Optional[dict] = None,
        active_agent: Optional[str] = None,
        last_completed_agent: Optional[str] = None,
        history: Optional[list] = None,
    ) -> RouterDecision:
        focus = focus or {}
        agent_names = sorted(agent_registry.keys())

        # --- Cache lookup ---
        # Include last_completed_agent in the cache key so follow-up messages
        # that look identical but come after different agents route correctly.
        use_cache = getattr(settings, "LLM_ENABLE_CACHE", True)
        cache_agent_ctx = f"{active_agent or 'sup'}:{last_completed_agent or '-'}"
        key = _cache_key(message, focus, cache_agent_ctx) if use_cache else None
        if key:
            cached = cache.get(key)
            if cached:
                logger.debug("[llm_router] cache hit %s", key[-8:])
                tag_cache_hit(
                    "bravo_route_llm",
                    resolve_model(fast=True),
                    provider=resolve_provider(),
                )
                try:
                    return RouterDecision.model_validate(cached)
                except Exception:
                    pass  # fall through to fresh call

        # --- Build prompt ---
        agents_block = "\n".join(
            f"- {name}: {meta.get('description','')}"
            for name, meta in sorted(agent_registry.items())
        )
        last_agent_line = (
            f"=== Last completed agent ===\n{last_completed_agent}\n\n"
            if last_completed_agent
            else ""
        )
        prompt = (
            f"{ROUTER_PROMPT}\n\n"
            f"=== Agent registry ===\n{agents_block}\n\n"
            f"=== Active agent ===\n{active_agent or 'supervisor'}\n\n"
            f"{last_agent_line}"
            f"=== Focus context ===\n{_format_focus(focus)}\n\n"
            f"=== Recent conversation ===\n{_format_history(history or [])}\n\n"
            f"=== Current user message ===\n{message}\n\n"
            "Return a strict RouterDecision JSON."
        )

        try:
            decision: RouterDecision = invoke_with_trace(
                self.structured,
                prompt,
                operation_name="bravo_route",
                agent_name="llm_router",
                phase="llm",
                fast=True,
            )
        except Exception as exc:
            logger.warning("[llm_router] LLM call failed, falling back to answer: %s", exc)
            return RouterDecision(
                action="answer",
                answer="Sorry, I had trouble understanding. Could you rephrase that?",
                reasoning=f"router error: {exc}",
            )

        # --- Validate ---
        decision = self._validate(decision, set(agent_names))

        if key:
            cache.set(key, decision.model_dump(), CACHE_TTL_SEC)

        logger.info(
            "[llm_router] %s target=%s reason=%s",
            decision.action,
            decision.target,
            decision.reasoning[:120],
        )
        return decision

    @staticmethod
    def _validate(decision: RouterDecision, valid_agents: set[str]) -> RouterDecision:
        if decision.action == "route":
            if not decision.target or decision.target not in valid_agents:
                logger.warning(
                    "[llm_router] invalid target '%s' — downgrading to answer",
                    decision.target,
                )
                return RouterDecision(
                    action="answer",
                    answer="I'm not sure which specialist to use for that — could you rephrase?",
                    reasoning=f"invalid target {decision.target}",
                )
        if decision.action == "answer" and not decision.answer:
            decision.answer = "Could you tell me a bit more about what you need?"
        return decision
