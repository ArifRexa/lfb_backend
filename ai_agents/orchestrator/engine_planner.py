"""Engine-side planner integration.

Bridges IntentClassifier + PlannerAgent + PlanExecutor into the existing
async AgentOrchestrator. v1 runs steps SEQUENTIALLY through the engine's
existing `_route_to_agent` to avoid duplicating the tool-loop / HITL state
that lives on the orchestrator. Parallel groups still run as parallel
asyncio tasks but each spawns its OWN ephemeral capture; results are
joined back before the next group.

Public entrypoint: `maybe_run_planner(orchestrator, user_message, state)`
Returns True if the planner handled the message (caller should return),
False if normal supervisor routing should proceed.
"""

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from asgiref.sync import sync_to_async
from django.conf import settings

from ai_agents.agents.intent_classifier import IntentClassifier
from ai_agents.agents.planner_agent import PlannerAgent
from ai_agents.agents.supervisor_agent import AGENT_REGISTRY
from ai_agents.orchestrator.summarizer import summarize_for_context
from ai_agents.schemas.plan import ExecutionPlan, IntentClassification, PlanStep

logger = logging.getLogger(__name__)


@dataclass
class _StepCapture:
    n: int
    agent: str
    intent: str
    success: bool = False
    output: str = ""
    summary: str = ""


@dataclass
class _PlanRun:
    plan: ExecutionPlan
    results: List[_StepCapture] = field(default_factory=list)

    def by_n(self, n: int) -> Optional[_StepCapture]:
        return next((r for r in self.results if r.n == n), None)


# Module-level singletons (lazy)
_classifier: Optional[IntentClassifier] = None
_planner: Optional[PlannerAgent] = None


def _get_classifier() -> IntentClassifier:
    global _classifier
    if _classifier is None:
        _classifier = IntentClassifier()
    return _classifier


def _get_planner() -> PlannerAgent:
    global _planner
    if _planner is None:
        _planner = PlannerAgent()
    return _planner


async def maybe_run_planner(orchestrator, user_message: str, state: dict) -> bool:
    """Try to handle a multi-domain query via the planner. Return True if handled."""
    if not getattr(settings, "BRAVO_USE_PLANNER", False):
        return False

    callbacks = orchestrator.callbacks
    plan_event = getattr(callbacks, "on_plan_event", None)

    try:
        classification: IntentClassification = await sync_to_async(
            _get_classifier().classify
        )(user_message, list(AGENT_REGISTRY.keys()))
    except Exception as exc:
        logger.warning("[planner] classifier failed, skipping: %s", exc)
        return False

    if plan_event:
        await plan_event(
            {
                "type": "intent_classified",
                "complexity": classification.complexity,
                "domains": classification.domains,
                "needs_plan": classification.needs_plan,
            }
        )

    if not classification.needs_plan:
        return False

    try:
        plan: ExecutionPlan = await sync_to_async(_get_planner().plan)(
            user_message, AGENT_REGISTRY
        )
    except Exception as exc:
        logger.warning("[planner] plan generation failed, falling back: %s", exc)
        return False

    if plan_event:
        await plan_event(
            {
                "type": "plan_created",
                "reasoning": plan.reasoning,
                "steps": [
                    {
                        "n": s.n,
                        "agent": s.agent,
                        "intent": s.intent,
                        "depends_on": s.depends_on,
                        "parallel_group": s.parallel_group,
                    }
                    for s in plan.steps
                ],
            }
        )

    run = _PlanRun(plan=plan)
    await _execute_plan(orchestrator, user_message, plan, run)

    final = _compose_final(user_message, run)
    await callbacks.on_response(final, agent="planner")
    if plan_event:
        await plan_event({"type": "plan_complete", "ok": all(r.success for r in run.results)})
    return True


# ---------------------------------------------------------------------------
# Plan execution (async, group-by-group)
# ---------------------------------------------------------------------------


async def _execute_plan(orchestrator, user_message: str, plan: ExecutionPlan, run: _PlanRun) -> None:
    remaining: List[PlanStep] = list(plan.steps)
    while remaining:
        ready = [s for s in remaining if all(_step_done_ok(run, d) for d in s.depends_on)]
        if not ready:
            logger.error("[planner] deadlock: %s", [s.n for s in remaining])
            for s in remaining:
                run.results.append(
                    _StepCapture(n=s.n, agent=s.agent, intent=s.intent, success=False,
                                 output="", summary="(skipped: dependency failed)")
                )
            return

        head = ready[0]
        if head.parallel_group == 0:
            batch = [head]
        else:
            batch = [s for s in ready if s.parallel_group == head.parallel_group]

        await asyncio.gather(*[_run_step(orchestrator, user_message, s, run) for s in batch])
        done = {s.n for s in batch}
        remaining = [s for s in remaining if s.n not in done]


def _step_done_ok(run: _PlanRun, n: int) -> bool:
    sr = run.by_n(n)
    return bool(sr and sr.success)


async def _run_step(orchestrator, user_message: str, step: PlanStep, run: _PlanRun) -> None:
    callbacks = orchestrator.callbacks
    plan_event = getattr(callbacks, "on_plan_event", None)

    if plan_event:
        await plan_event({"type": "plan_step_start", "n": step.n, "agent": step.agent, "intent": step.intent})

    context_brief = _build_context(step, user_message, run)
    step_query = f"{step.intent}\n\nContext:\n{context_brief}"

    capture: Dict[str, Any] = {"output_parts": [], "errored": False, "error": ""}

    # Wrap on_response to capture this step's output instead of streaming to user
    orig_on_response = callbacks.on_response
    orig_on_error = callbacks.on_error

    async def capture_response(content: str, agent: str = "", **_kw):
        capture["output_parts"].append(content)

    async def capture_error(err: Any, **_kw):
        capture["errored"] = True
        capture["error"] = str(err)

    callbacks.on_response = capture_response
    callbacks.on_error = capture_error
    try:
        try:
            agent = await sync_to_async(orchestrator.supervisor.get_agent)(step.agent)
        except Exception as exc:
            logger.exception("[planner] failed to instantiate %s", step.agent)
            run.results.append(_StepCapture(
                n=step.n, agent=step.agent, intent=step.intent,
                success=False, output="", summary=f"agent error: {exc}",
            ))
            return

        if not agent:
            run.results.append(_StepCapture(
                n=step.n, agent=step.agent, intent=step.intent,
                success=False, output="", summary="agent not found",
            ))
            return

        # Ensure orchestrator.active_agent is set for the duration of the step
        # so _tool_loop can call continue_with_tool_results on it. Restore
        # the prior value after the step to avoid leaking planner state into
        # the main conversation flow.
        prior_active_agent = orchestrator.active_agent
        orchestrator.active_agent = agent
        try:
            decision = await sync_to_async(agent.get_llm_decision)(step_query, {"messages": []})
            await orchestrator._tool_loop(decision, step.agent)
        except Exception as exc:
            logger.exception("[planner] step %d (%s) crashed", step.n, step.agent)
            capture["errored"] = True
            capture["error"] = str(exc)
        finally:
            orchestrator.active_agent = prior_active_agent
    finally:
        callbacks.on_response = orig_on_response
        callbacks.on_error = orig_on_error

    raw_output = "\n".join(capture["output_parts"]).strip()
    success = bool(raw_output) and not capture["errored"]
    summary = ""
    if success and len(raw_output) >= 400:
        try:
            summary = await sync_to_async(summarize_for_context)(raw_output)
        except Exception as exc:
            logger.warning("[planner] summarize failed: %s", exc)
            summary = raw_output[:600]
    else:
        summary = raw_output or capture["error"]

    run.results.append(_StepCapture(
        n=step.n, agent=step.agent, intent=step.intent,
        success=success, output=raw_output, summary=summary,
    ))

    if plan_event:
        await plan_event({
            "type": "plan_step_done",
            "n": step.n,
            "agent": step.agent,
            "success": success,
        })


def _build_context(step: PlanStep, user_message: str, run: _PlanRun) -> str:
    if not step.depends_on:
        return f"Original user query: {user_message}"
    lines = [f"Original user query: {user_message}", "", "Prior step results:"]
    for dep in step.depends_on:
        sr = run.by_n(dep)
        if sr and sr.success:
            lines.append(f"[step {dep} — {sr.agent}] {sr.summary or sr.output}")
    return "\n".join(lines)


def _compose_final(user_message: str, run: _PlanRun) -> str:
    parts = []
    for sr in run.results:
        if sr.success:
            parts.append(f"**{sr.agent}**: {sr.summary or sr.output}")
        else:
            parts.append(f"**{sr.agent}** (failed): {sr.summary or 'no output'}")
    return "\n\n".join(parts) if parts else "No results."
