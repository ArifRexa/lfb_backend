"""PlannerAgent — produces an ExecutionPlan for multi-domain queries.

Runs only when IntentClassifier marks a query as multi_domain. Uses the
default (Sonnet / gpt-4o-mini) model with structured output.
"""

import logging
from typing import Dict, List

from ai_agents.agents.base import get_llm
from ai_agents.observability.invoke import invoke_with_trace
from ai_agents.schemas.plan import ExecutionPlan, PlanStep

logger = logging.getLogger(__name__)


SYSTEM_PROMPT = """You are Bravo's READ-ONLY planner. Given a multi-domain
READ query (show/list/find/summarize/compare), produce a minimal
ExecutionPlan to answer it.

HARD RULES:
1. READ-ONLY. NEVER plan steps that create, update, delete, send, draft, or
   otherwise mutate data. If the query requires any write, refuse by
   producing a single step: agent="supervisor", intent="Query requires write
   operations — route via supervisor". The caller will skip the plan.
2. SEQUENTIAL. Always set parallel_group=0 for every step. Parallel execution
   is not yet safe in the current orchestrator.
3. Use the FEWEST steps that satisfy the query.
4. `agent` MUST be one of the provided agent names.
5. Each step's `intent` is ONE concrete sentence the executing agent will read.
6. Ordering: step N may only depend on steps with smaller N.

Example — "Show unpaid invoices for Acme and list their open projects":
{
  "reasoning": "Resolve client first, then fetch invoices and projects sequentially.",
  "steps": [
    {"n":1,"agent":"client_management","intent":"Resolve client 'Acme' to client_id","depends_on":[],"parallel_group":0},
    {"n":2,"agent":"billing_management","intent":"List unpaid invoices for client_id from step 1","depends_on":[1],"parallel_group":0},
    {"n":3,"agent":"project_management","intent":"List open projects for client_id from step 1","depends_on":[1],"parallel_group":0}
  ]
}"""


class PlannerAgent:
    """Generates ExecutionPlan from a query + agent registry."""

    def __init__(self) -> None:
        self.llm = get_llm(fast=False, temperature=0.0, max_tokens=1500)
        self.structured = self.llm.with_structured_output(ExecutionPlan)

    def plan(
        self, query: str, agent_registry: Dict[str, dict], context_hint: str = ""
    ) -> ExecutionPlan:
        agents_block = "\n".join(
            f"- {name}: {meta.get('description','')}"
            for name, meta in sorted(agent_registry.items())
        )
        prompt = (
            f"{SYSTEM_PROMPT}\n\n"
            f"Available agents:\n{agents_block}\n\n"
            + (f"Context: {context_hint}\n\n" if context_hint else "")
            + f"User query:\n{query}"
        )
        plan = invoke_with_trace(
                self.structured,
                prompt,
                operation_name="bravo_plan",
                agent_name="planner_agent",
                phase="llm",
                fast=False,
            )
        plan = self._validate(plan, set(agent_registry.keys()))
        # Defensive: force sequential regardless of what the LLM returned.
        for step in plan.steps:
            step.parallel_group = 0
        logger.info(
            "[planner] %d steps, parallel groups: %s",
            len(plan.steps),
            sorted({s.parallel_group for s in plan.steps if s.parallel_group}),
        )
        return plan

    @staticmethod
    def _validate(plan: ExecutionPlan, valid_agents: set[str]) -> ExecutionPlan:
        seen: set[int] = set()
        cleaned: List[PlanStep] = []
        for step in plan.steps:
            if step.agent not in valid_agents:
                logger.warning("[planner] dropping step with unknown agent: %s", step.agent)
                continue
            for dep in step.depends_on:
                if dep not in seen and dep != step.n:
                    logger.warning(
                        "[planner] step %d depends on missing/forward step %d — clearing",
                        step.n,
                        dep,
                    )
                    step.depends_on = [d for d in step.depends_on if d in seen]
                    break
            cleaned.append(step)
            seen.add(step.n)
        if not cleaned:
            raise ValueError("Planner produced no valid steps")
        plan.steps = cleaned
        return plan
