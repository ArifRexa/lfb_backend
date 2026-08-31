"""Perceiver — phase 1 of the Bravo Brain.

A single cheap LLM call that reads a user command and returns an ``IntentFrame``:
what kind of command is this, which agents/tools it likely touches, and whether
it can be answered in one hop (the fast-lane) or needs full planning.

This is the brain's equivalent of "understand the question first". It replaces
the read-only ``IntentClassifier`` with a richer frame that also drives the
fast-lane and the clarify decision.
"""

import logging
from typing import Dict, List

from ai_agents.agents.base import get_llm
from ai_agents.observability.invoke import invoke_with_trace
from ai_agents.brain.schemas import IntentFrame

logger = logging.getLogger(__name__)


SYSTEM_PROMPT = """You are Bravo's perception layer. Bravo is a JARVIS-style
operator for a project-management business system. Read ONE user command and
classify it into an IntentFrame. Do not answer the command — only classify it.

Pick `mode`:
- "direct": ONE agent can satisfy this in a single hop — a plain lookup
  ("show project C001", "list overdue tasks") OR a single, fully-specified
  write ("mark task 42 done"). Set `direct_agent` to that agent.
- "delegate": the command maps to exactly ONE dedicated guided flow listed
  under "Dedicated guided flows" below (creating a project, quote, proposal,
  opportunity, invoice, planning tasks, onboarding a team, etc.) and that single
  flow fully covers the request. These flows own their own multi-turn Q&A — hand
  the WHOLE thing to them, do not break it into tool steps. Set `delegate_agent`
  to the flow's agent and, if a workflow id is shown, `delegate_workflow` to it.
  Prefer this whenever ONE flow matches, even if the user hasn't supplied every
  detail (the flow will ask). Use delegate ONLY when a single flow suffices — if
  the request strings together several actions ("create a quote AND THEN a
  proposal", "create the project then assign tasks"), it is "task", not delegate.
- "query": a READ request that spans 2+ lookups or domains
  ("summarize everything about client Acme", "compare PO X to invoice Y").
- "task": needs one or more WRITES/actions that DON'T map to a single dedicated
  flow ("update these 3 task statuses", "create a quote for Acme then email it"
  — a multi-flow pipeline).
- "ambiguous": under-specified — a required entity is missing and you cannot
  proceed without it AND no dedicated flow can ask for it ("compare the quotes"
  with nothing named). Set needs_clarification=true and write ONE
  clarifying_question. Make the question PROACTIVE: if a client/project is in
  focus or memory, name it and offer 2-3 concrete options the user likely wants
  (e.g. "Do you mean Acme? I can review their open projects, recent quotes, or
  flag a revision — which?") rather than a bare "what do you need?".

Rules:
- `direct_agent`, `delegate_agent`, and `candidate_domains` MUST be names from
  the provided lists.
- Prefer "delegate" over "task" whenever a single dedicated flow covers the goal.
- Prefer "direct" when truly one-hop — it keeps trivial commands fast.
- Only set needs_clarification=true when planning is genuinely impossible
  without the missing fact. A vague-but-workable request is "query"/"task";
  a request that maps to a flow is "delegate" (the flow collects the details).
- `summary` = one sentence restating the user's actual goal.
- `entities`: extract codes/names you actually see. Never invent values."""


class Perceiver:
    """One-shot perception. ``perceive(message, agent_registry)`` -> IntentFrame."""

    def __init__(self) -> None:
        self.llm = get_llm(fast=True, temperature=0.0, max_tokens=400)
        self.structured = self.llm.with_structured_output(IntentFrame)

    def perceive(
        self,
        message: str,
        agent_registry: Dict[str, dict],
        focus_text: str = "",
        history_text: str = "",
        flows_text: str = "",
        memory_text: str = "",
    ) -> IntentFrame:
        agents_block = "\n".join(
            f"- {name}: {meta.get('description', '')}"
            for name, meta in sorted(agent_registry.items())
        )
        flows_block = ""
        if flows_text:
            flows_block = (
                "\nDedicated guided flows (prefer mode=delegate when one matches):\n"
                f"{flows_text}\n"
            )
        context_block = ""
        if memory_text:
            context_block += (
                "\nWhat you remember from this user's earlier sessions (use it to "
                f"resolve references and stay continuous):\n{memory_text}\n"
            )
        if focus_text:
            context_block += (
                "\nWhat's already in focus (resolve pronouns like 'it'/'that'/'their' "
                f"against this — do NOT treat a referenced entity as missing):\n{focus_text}\n"
            )
        if history_text:
            context_block += f"\nRecent conversation (most recent last):\n{history_text}\n"
        prompt = (
            f"{SYSTEM_PROMPT}\n\n"
            f"Available agents:\n{agents_block}\n"
            f"{flows_block}"
            f"{context_block}\n"
            f"User command:\n{message}"
        )
        try:
            frame: IntentFrame = invoke_with_trace(self.structured, prompt, operation_name="brain_perceive", agent_name="brain_perceiver", phase="llm", fast=True)
        except Exception as exc:
            logger.warning("[perceive] failed, defaulting to direct/supervisor: %s", exc)
            return IntentFrame(
                mode="direct",
                summary=message[:200],
                candidate_domains=[],
                direct_agent=None,
            )

        frame = self._sanitize(frame, set(agent_registry.keys()))
        logger.info(
            "[perceive] mode=%s direct_agent=%s delegate_agent=%s domains=%s clarify=%s",
            frame.mode,
            frame.direct_agent,
            frame.delegate_agent,
            frame.candidate_domains,
            frame.needs_clarification,
        )
        return frame

    @staticmethod
    def _sanitize(frame: IntentFrame, valid_agents: set[str]) -> IntentFrame:
        # Drop hallucinated agent names.
        frame.candidate_domains = [d for d in frame.candidate_domains if d in valid_agents]
        if frame.direct_agent and frame.direct_agent not in valid_agents:
            frame.direct_agent = None
        if frame.delegate_agent and frame.delegate_agent not in valid_agents:
            frame.delegate_agent = None
        # Consistency: direct mode needs a target; clarify needs a question.
        if frame.mode == "direct" and not frame.direct_agent:
            frame.direct_agent = frame.candidate_domains[0] if frame.candidate_domains else None
        # Delegate mode needs a target agent; if the LLM lost it, demote to task
        # so the planner still produces something rather than a dead end.
        if frame.mode == "delegate" and not frame.delegate_agent:
            frame.mode = "task"
        if frame.mode == "ambiguous":
            frame.needs_clarification = True
            if not frame.clarifying_question:
                frame.clarifying_question = (
                    "Could you give me a bit more detail so I can act on that?"
                )
        return frame
