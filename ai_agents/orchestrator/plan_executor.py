"""Executes an ExecutionPlan: parallel groups via threads, replan on failure.

This is a synchronous executor (Django code is sync; agents wrap LangChain).
Parallel groups use a ThreadPoolExecutor — fine since each agent.run() is
LLM/IO bound. Async migration is a later optimization.

Public API
----------
PlanExecutor(plan, agent_factory, *, on_event=None, max_replans=1)
    .run(initial_query) -> dict {step_results, final_output, errors, replanned}

`agent_factory(name) -> object with .run(query, context_brief) -> dict`
allows the executor to stay decoupled from engine.py wiring.
"""

import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from ai_agents.orchestrator.summarizer import summarize_for_context
from ai_agents.schemas.plan import ExecutionPlan, PlanStep

logger = logging.getLogger(__name__)


@dataclass
class StepResult:
    n: int
    agent: str
    intent: str
    success: bool
    output: str = ""
    summary: str = ""
    error: str = ""


@dataclass
class ExecutionResult:
    step_results: List[StepResult] = field(default_factory=list)
    final_output: str = ""
    errors: List[str] = field(default_factory=list)
    replanned: bool = False


AgentFactory = Callable[[str], Any]
EventCb = Callable[[Dict[str, Any]], None]
Replanner = Callable[[str, List[StepResult], List[PlanStep]], Optional[ExecutionPlan]]


class PlanExecutor:
    def __init__(
        self,
        plan: ExecutionPlan,
        agent_factory: AgentFactory,
        *,
        on_event: Optional[EventCb] = None,
        replanner: Optional[Replanner] = None,
        max_replans: int = 1,
        max_workers: int = 4,
    ) -> None:
        self.plan = plan
        self.agent_factory = agent_factory
        self.on_event = on_event or (lambda _ev: None)
        self.replanner = replanner
        self.max_replans = max_replans
        self.max_workers = max_workers

    def run(self, initial_query: str) -> ExecutionResult:
        result = ExecutionResult()
        self._emit({"type": "plan_created", "steps": len(self.plan.steps)})

        remaining: List[PlanStep] = list(self.plan.steps)
        results_by_n: Dict[int, StepResult] = {}
        replans_used = 0

        while remaining:
            ready = self._ready_steps(remaining, results_by_n)
            if not ready:
                msg = f"No runnable steps remain (deadlock). pending={[s.n for s in remaining]}"
                logger.error("[plan_executor] %s", msg)
                result.errors.append(msg)
                break

            batch = self._pick_batch(ready)
            batch_results = self._run_batch(batch, results_by_n, initial_query)

            for sr in batch_results:
                results_by_n[sr.n] = sr
                result.step_results.append(sr)
                self._emit(
                    {
                        "type": "plan_step_done",
                        "n": sr.n,
                        "agent": sr.agent,
                        "success": sr.success,
                    }
                )

            failed = [sr for sr in batch_results if not sr.success]
            done_ns = {sr.n for sr in batch_results}
            remaining = [s for s in remaining if s.n not in done_ns]

            if failed and self.replanner and replans_used < self.max_replans:
                logger.info(
                    "[plan_executor] %d step(s) failed — attempting replan", len(failed)
                )
                self._emit({"type": "plan_replan", "failed": [f.n for f in failed]})
                new_plan = self.replanner(initial_query, result.step_results, remaining)
                replans_used += 1
                if new_plan:
                    result.replanned = True
                    remaining = list(new_plan.steps)
                    self._emit(
                        {"type": "plan_replanned", "new_steps": len(remaining)}
                    )

        result.final_output = self._compose_final(result.step_results, initial_query)
        self._emit({"type": "plan_complete", "ok": not result.errors})
        return result

    # -- internals ----------------------------------------------------------

    def _emit(self, event: Dict[str, Any]) -> None:
        try:
            self.on_event(event)
        except Exception as exc:  # noqa: BLE001 — never let telemetry break execution
            logger.debug("[plan_executor] event cb error: %s", exc)

    @staticmethod
    def _ready_steps(
        remaining: List[PlanStep], done: Dict[int, StepResult]
    ) -> List[PlanStep]:
        done_ok = {n for n, sr in done.items() if sr.success}
        return [s for s in remaining if all(d in done_ok for d in s.depends_on)]

    @staticmethod
    def _pick_batch(ready: List[PlanStep]) -> List[PlanStep]:
        # Take the first ready step's parallel_group; if 0, just that step.
        head = ready[0]
        if head.parallel_group == 0:
            return [head]
        return [s for s in ready if s.parallel_group == head.parallel_group]

    def _run_batch(
        self,
        batch: List[PlanStep],
        prior: Dict[int, StepResult],
        initial_query: str,
    ) -> List[StepResult]:
        if len(batch) == 1:
            return [self._run_step(batch[0], prior, initial_query)]

        results: List[StepResult] = []
        with ThreadPoolExecutor(max_workers=min(self.max_workers, len(batch))) as pool:
            futures = {
                pool.submit(self._run_step, step, prior, initial_query): step
                for step in batch
            }
            for fut in as_completed(futures):
                results.append(fut.result())
        # keep stable order by step n
        results.sort(key=lambda sr: sr.n)
        return results

    def _run_step(
        self,
        step: PlanStep,
        prior: Dict[int, StepResult],
        initial_query: str,
    ) -> StepResult:
        self._emit({"type": "plan_step_start", "n": step.n, "agent": step.agent})
        context_brief = self._build_context(step, prior, initial_query)
        try:
            agent = self.agent_factory(step.agent)
        except Exception as exc:
            return StepResult(
                n=step.n,
                agent=step.agent,
                intent=step.intent,
                success=False,
                error=f"agent_factory failed: {exc}",
            )

        try:
            run_kwargs = {"query": f"{step.intent}\n\nContext:\n{context_brief}"}
            raw = agent.run(**run_kwargs) if callable(getattr(agent, "run", None)) else None
            if isinstance(raw, dict):
                output = str(raw.get("output", "") or raw.get("answer", "") or raw)
                success = bool(raw.get("success", True))
                err = str(raw.get("error", "")) if not success else ""
            else:
                output = str(raw or "")
                success = bool(output)
                err = "" if success else "agent returned empty output"
        except Exception as exc:
            logger.exception("[plan_executor] step %d (%s) crashed", step.n, step.agent)
            return StepResult(
                n=step.n,
                agent=step.agent,
                intent=step.intent,
                success=False,
                error=str(exc),
            )

        summary = summarize_for_context(output) if success else ""
        return StepResult(
            n=step.n,
            agent=step.agent,
            intent=step.intent,
            success=success,
            output=output,
            summary=summary,
            error=err,
        )

    @staticmethod
    def _build_context(
        step: PlanStep, prior: Dict[int, StepResult], initial_query: str
    ) -> str:
        if not step.depends_on:
            return f"Original user query: {initial_query}"
        lines = [f"Original user query: {initial_query}", "", "Prior step results:"]
        for dep in step.depends_on:
            sr = prior.get(dep)
            if sr and sr.success:
                lines.append(f"[step {dep} — {sr.agent}] {sr.summary or sr.output}")
        return "\n".join(lines)

    @staticmethod
    def _compose_final(results: List[StepResult], initial_query: str) -> str:
        parts = [f"Query: {initial_query}", ""]
        for sr in results:
            tag = "OK" if sr.success else "FAIL"
            body = sr.summary or sr.output or sr.error
            parts.append(f"[{tag}] step {sr.n} ({sr.agent}): {body}")
        return "\n".join(parts)
