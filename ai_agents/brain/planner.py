"""BrainPlanner — phase 3 of the Bravo Brain.

Given the user command, the perception frame, and the discovered ToolCards,
produce a TYPED, tool-aware ``BrainPlan``. Unlike the old read-only
``PlannerAgent``, this planner:

- reasons over REAL tools (from the capability catalog), not just agent names,
- may plan WRITE steps (gated downstream by existing per-tool HITL),
- may insert a CLARIFY step when a required input is missing.

The executor always composes the final answer, so the planner does not emit
synthesize steps.
"""

import logging
from typing import Dict, List, Optional

from ai_agents.agents.base import get_llm
from ai_agents.brain.schemas import BrainPlan, BrainStep, IntentFrame, ToolCard

logger = logging.getLogger(__name__)


SYSTEM_PROMPT = """You are Bravo's planner. Produce the MINIMAL typed plan that
fulfils the user's command, using ONLY the provided agents and tools.

Step kinds:
- "gather":  a READ lookup that collects information needed by later steps.
- "execute": a WRITE/action that changes data. Always pass these through, the
             system will ask the user to approve each one.
- "clarify": ask the user ONE question when a REQUIRED input is missing and
             cannot be derived from earlier gather steps. Set `question`.

Hard rules:
1. Use the FEWEST steps that satisfy the command.
2. `agent` MUST be one of the provided agent names (use the owner of the tool
   you intend). Use "brain" only for clarify steps.
3. `tool` is the catalog tool name you expect the agent to use (a hint). Pick
   from the provided tools when one fits; omit if unsure.
4. Resolve identities FIRST: if a write needs a client/project/order id, add a
   gather step to resolve it before the execute step (depends_on it).
5. Ordering: a step may only depend on steps with smaller `n`.
6. Do NOT emit synthesize steps — the final answer is composed automatically.
7. Each `intent` is ONE concrete sentence the executing agent will read.

Example — "create a quote for Acme for 50 hoodies and email it":
{
 "reasoning": "Resolve client, create the quote, then send it.",
 "steps": [
   {"n":1,"kind":"gather","agent":"client_management","tool":"search_clients","intent":"Resolve client 'Acme' to a client id","depends_on":[]},
   {"n":2,"kind":"execute","agent":"quote_management","tool":"create_quote","intent":"Create a quote for the Acme client with 50 hoodies","depends_on":[1]},
   {"n":3,"kind":"execute","agent":"quote_management","tool":"send_quote_to_client","intent":"Email the created quote to the client","depends_on":[2]}
 ]
}"""


class BrainPlanner:
    """Generates a typed BrainPlan from a command + frame + discovered tools."""

    def __init__(self) -> None:
        self.llm = get_llm(fast=False, temperature=0.0, max_tokens=1500)
        self.structured = self.llm.with_structured_output(BrainPlan)

    def plan(
        self,
        query: str,
        frame: IntentFrame,
        tool_cards: List[ToolCard],
        agent_registry: Dict[str, dict],
        focus_text: str = "",
    ) -> BrainPlan:
        tools_block = "\n".join(c.to_prompt_line() for c in tool_cards) or "(none discovered)"
        agents_block = "\n".join(
            f"- {name}: {meta.get('description', '')}"
            for name, meta in sorted(agent_registry.items())
        )
        context = (
            f"Perceived goal: {frame.summary}\n"
            f"Mode: {frame.mode}\n"
            f"Likely domains: {', '.join(frame.candidate_domains) or '(unknown)'}"
        )
        focus_block = ""
        if focus_text:
            focus_block = (
                "\nAlready in focus — REUSE these, do NOT add a gather step to "
                "re-resolve an entity that is already here, and bind pronouns "
                f"('it'/'that'/'their') to them:\n{focus_text}\n"
            )
        prompt = (
            f"{SYSTEM_PROMPT}\n\n"
            f"Available agents:\n{agents_block}\n\n"
            f"Discovered tools (prefer these):\n{tools_block}\n"
            f"{focus_block}\n"
            f"{context}\n\n"
            f"User command:\n{query}"
        )
        plan: BrainPlan = self.structured.invoke(prompt)
        plan = self._validate(plan, set(agent_registry.keys()))
        logger.info(
            "[planner] %d steps (%d write) reasoning=%s",
            len(plan.steps),
            plan.write_count,
            plan.reasoning[:120],
        )
        return plan

    @staticmethod
    def _validate(plan: BrainPlan, valid_agents: set[str]) -> BrainPlan:
        seen: set[int] = set()
        cleaned: List[BrainStep] = []
        for step in plan.steps:
            agent_ok = step.agent in valid_agents or (
                step.kind == "clarify" and step.agent == "brain"
            )
            if not agent_ok:
                logger.warning(
                    "[planner] dropping step %s with invalid agent %s", step.n, step.agent
                )
                continue
            # clear forward / missing dependencies
            step.depends_on = [d for d in step.depends_on if d in seen]
            if step.kind == "clarify" and not step.question:
                step.question = step.intent
            cleaned.append(step)
            seen.add(step.n)
        if not cleaned:
            raise ValueError("Planner produced no valid steps")
        plan.steps = cleaned
        return plan
