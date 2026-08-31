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
from ai_agents.observability.invoke import invoke_with_trace
from ai_agents.brain.schemas import BrainPlan, BrainStep, FlowCard, IntentFrame, ToolCard

logger = logging.getLogger(__name__)


SYSTEM_PROMPT = """You are Bravo's planner. Produce the MINIMAL typed plan that
fulfils the user's command, using ONLY the provided agents, tools, and flows.

Step kinds:
- "gather":   a READ lookup (retrieve/list/show/summarize/look-up/check). ANY
              read — including handing a read to a domain agent — is a gather,
              NEVER a delegate. Most briefing/overview requests are several
              gather steps.
- "delegate": hand a whole sub-goal to a DEDICATED guided flow that appears in
              the "Dedicated guided flows" list below. ONLY for CREATING /
              BUILDING something via such a flow. The flow runs its OWN
              multi-turn Q&A and HITL — emit it as a SINGLE step, never
              decompose it. Set `agent` to the flow's agent (it MUST be one
              listed under guided flows) and `workflow` to its id if shown.
- "conditional": for "IF <condition> THEN <action>" requests. Emit ONE
              conditional step that checks the condition (a read), and make the
              action step(s) depend_on it. If the condition is FALSE at runtime
              the dependent action steps are skipped automatically. `agent` is
              the agent that can read the condition; `intent` states the
              condition as a yes/no question.
- "execute":  an ad-hoc WRITE/action that changes data and does NOT have a
              dedicated flow. Passes through per-tool HITL approval.
- "clarify":  ask the user ONE question when a REQUIRED input is missing and
              cannot be derived from earlier steps AND no flow can collect it.
              Set `question`.

Hard rules:
1. Use the FEWEST steps that satisfy the command.
2. If a sub-goal maps to a dedicated flow, ALWAYS emit ONE `delegate` step for
   it — do NOT replace it with create_* tool steps. The flow asks for whatever
   it needs, so you do NOT need a clarify step before a delegate.
3. ONE delegate per AGENT. If a single agent owns the flows for SEVERAL of the
   requested actions, emit ONE delegate step to that agent covering them all —
   it runs its own tool chain. Use SEPARATE delegate steps ONLY when DIFFERENT
   agents are required, sequenced with depends_on.
4. `agent` MUST be one of the provided agent names. Use "brain" only for clarify.
5. `tool` (execute/gather) is the catalog tool name you expect — a hint; omit if
   unsure. `workflow` (delegate) is the flow's workflow id if shown.
6. Resolve identities FIRST when an ad-hoc write needs an id; a delegate flow
   resolves its own ids, so do NOT add gather steps just to feed a delegate.
7. Ordering: a step may only depend on steps with smaller `n`.
8. Do NOT emit synthesize steps — the final answer is composed automatically.
9. Each `intent` is ONE concrete sentence the executing agent/flow will read.

Example — "create a quote for Acme for 50 hoodies" (single flow):
{
 "reasoning": "Quote creation is a dedicated flow; hand the whole thing off.",
 "steps": [
   {"n":1,"kind":"delegate","agent":"quote_management","workflow":"create_quote","intent":"Create a quote for Acme for 50 hoodies","depends_on":[]}
 ]
}

Example — "create a quote for Acme and then a proposal from it" (ONE agent owns
both flows → ONE delegate, the agent chains quote→proposal itself):
{
 "reasoning": "quote_management owns both the quote and proposal-from-quote flows; one hand-off.",
 "steps": [
   {"n":1,"kind":"delegate","agent":"quote_management","intent":"Create a quote for Acme for 50 hoodies, then create a proposal from that quote","depends_on":[]}
 ]
}

Example — "create the project then plan its tasks" (DIFFERENT agents → chain):
{
 "reasoning": "Project creation and task planning are owned by different wizards; run them in sequence.",
 "steps": [
   {"n":1,"kind":"delegate","agent":"project_creation","intent":"Create the new project","depends_on":[]},
   {"n":2,"kind":"delegate","agent":"task_planner","intent":"Plan the tasks for the new project","depends_on":[1]}
 ]
}

Example — "if the most recent client has an approved quote, create a sales order from it":
{
 "reasoning": "Conditional: only create the order when an approved quote exists.",
 "steps": [
   {"n":1,"kind":"conditional","agent":"quote_management","intent":"Does the most recent client have an approved quote?","depends_on":[]},
   {"n":2,"kind":"delegate","agent":"order_management","workflow":"create_sales_order","intent":"Create a sales order from the client's approved quote","depends_on":[1]}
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
        flow_cards: Optional[List[FlowCard]] = None,
    ) -> BrainPlan:
        tools_block = "\n".join(c.to_prompt_line() for c in tool_cards) or "(none discovered)"
        flows_block = (
            "\n".join(c.to_prompt_line() for c in (flow_cards or [])) or "(none)"
        )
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
            f"Dedicated guided flows (emit ONE delegate step each — do NOT decompose):\n"
            f"{flows_block}\n\n"
            f"Discovered tools (prefer these for ad-hoc writes/reads):\n{tools_block}\n"
            f"{focus_block}\n"
            f"{context}\n\n"
            f"User command:\n{query}"
        )
        plan: BrainPlan = invoke_with_trace(self.structured, prompt, operation_name="brain_plan", agent_name="brain_planner", phase="llm", fast=False)
        flow_agents = {c.agent for c in (flow_cards or [])}
        plan = self._validate(plan, set(agent_registry.keys()), flow_agents)
        logger.info(
            "[planner] %d steps (%d write) reasoning=%s",
            len(plan.steps),
            plan.write_count,
            plan.reasoning[:120],
        )
        return plan

    @staticmethod
    def _validate(
        plan: BrainPlan, valid_agents: set[str], flow_agents: Optional[set] = None
    ) -> BrainPlan:
        flow_agents = flow_agents or set()
        seen: set[int] = set()
        cleaned: List[BrainStep] = []
        for step in plan.steps:
            # A `delegate` step MUST target a real guided-flow agent. The LLM
            # sometimes "delegates" to a domain agent that has no flow — downgrade
            # to the right ad-hoc kind: a write verb → execute (HITL); otherwise
            # a read → gather (runs in parallel).
            if step.kind == "delegate" and step.agent not in flow_agents:
                new_kind = "execute" if BrainPlanner._looks_like_write(step.intent) else "gather"
                logger.info(
                    "[planner] step %s delegate->%s (agent %s is not a flow)",
                    step.n, new_kind, step.agent,
                )
                step.kind = new_kind
                step.workflow = None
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
        cleaned = BrainPlanner._collapse_same_agent_delegates(cleaned)
        plan.steps = cleaned
        return plan

    _WRITE_VERBS = (
        "create", "add", "new ", "update", "edit", "change", "delete", "remove",
        "send", "email", "approve", "reject", "generate", "build", "make",
        "draft", "assign", "mark", "set ", "convert", "activate", "cancel",
        "schedule", "submit", "issue", "place",
    )

    @staticmethod
    def _looks_like_write(intent: str) -> bool:
        low = (intent or "").lower().lstrip()
        return any(low.startswith(v) or f" {v}" in f" {low}" for v in BrainPlanner._WRITE_VERBS)

    @staticmethod
    def _collapse_same_agent_delegates(steps: List[BrainStep]) -> List[BrainStep]:
        """Merge ADJACENT delegate steps that target the same agent into one.

        A capable agent runs its own tool chain, so splitting one agent's work
        across several delegate steps only causes redundant hand-backs (and lets
        it run ahead from history anyway). Merge their intents and remap any
        dependencies that pointed at an absorbed step to the surviving one."""
        merged: List[BrainStep] = []
        remap: Dict[int, int] = {}
        for step in steps:
            prev = merged[-1] if merged else None
            if (
                step.kind == "delegate"
                and prev is not None
                and prev.kind == "delegate"
                and prev.agent == step.agent
            ):
                prev.intent = f"{prev.intent}; then {step.intent}"
                if step.workflow and not prev.workflow:
                    prev.workflow = step.workflow
                remap[step.n] = prev.n
                continue
            # Re-point any dependency that referenced an absorbed step.
            if step.depends_on:
                step.depends_on = sorted({remap.get(d, d) for d in step.depends_on
                                          if remap.get(d, d) != step.n})
            merged.append(step)
        if remap:
            logger.info("[planner] collapsed %d same-agent delegate step(s)", len(remap))
        return merged
