"""BrainExecutor — phase 3/4 of the Bravo Brain.

Runs the typed BrainPlan one step at a time against the existing orchestrator
primitives. Each step routes through ``orchestrator._tool_loop`` exactly like a
normal agent turn, so:

- gather (read) steps auto-execute,
- execute (write) steps pass through the existing per-tool HITL approval,

without the executor needing to re-implement any of that. The executor's own
job is: feed prior-step context into each step, capture each step's output,
and compose ONE coherent final answer (real synthesis, not concatenation).

Clarify steps and the plan-preview gate are driven by ``brain.py`` — the
executor only runs gather/execute steps.
"""

import asyncio
import json
import logging
from typing import Any, Dict, List, Optional

from asgiref.sync import sync_to_async

from ai_agents.agents.base import get_llm
from ai_agents.observability.invoke import invoke_with_trace
from ai_agents.observability.invoke import invoke_with_trace
from ai_agents.observability.invoke import invoke_with_trace
from ai_agents.brain.schemas import BrainPlan, BrainStep, StepResult
from ai_agents.orchestrator.summarizer import summarize_for_context
from ai_agents.tools._scope import reset_acting_user, set_acting_user
from ai_agents.utils.llm_content import coerce_to_text

logger = logging.getLogger(__name__)

_GATHER_TOOL_TIMEOUT = 30


class BrainExecutor:
    """Executes BrainPlan steps via the orchestrator and synthesizes results."""

    def __init__(self, orchestrator) -> None:
        self.orch = orchestrator

    # -- step running -----------------------------------------------------
    def ready_steps(self, remaining: List[BrainStep], done_ok: set[int]) -> List[BrainStep]:
        """Steps whose dependencies have all completed successfully, in order."""
        return [s for s in remaining if all(d in done_ok for d in s.depends_on)]

    async def run_step(
        self,
        step: BrainStep,
        query: str,
        results: List[StepResult],
        state: dict | None = None,
    ) -> StepResult:
        """Run a single gather/execute step through the orchestrator tool loop."""
        callbacks = self.orch.callbacks
        plan_event = getattr(callbacks, "on_plan_event", None)
        if plan_event:
            await plan_event(
                {"type": "brain_step_start", "n": step.n, "kind": step.kind,
                 "agent": step.agent, "intent": step.intent}
            )

        step_query = self._build_step_query(step, query, results)
        capture: Dict[str, Any] = {"parts": [], "errored": False, "error": ""}

        # Fully isolate the step. ``_tool_loop`` drives turn-terminal callbacks
        # (on_status "complete", the agent_reply_v2 envelope, etc.) that would
        # otherwise leak to the socket and end the turn mid-plan. We capture the
        # text, swallow the rest, and let ONLY on_approval_request through so
        # write steps still surface real HITL cards to the user.
        def _append(text):
            text = (text or "").strip()
            if text and text not in capture["parts"]:
                capture["parts"].append(text)

        orig = {
            "on_response": callbacks.on_response,
            "on_error": callbacks.on_error,
            "on_status": callbacks.on_status,
            "on_agent_reply": getattr(callbacks, "on_agent_reply", None),
            "on_interactive": getattr(callbacks, "on_interactive", None),
        }

        async def cap_response(content: str = "", agent: str = "", **_kw):
            _append(content)

        async def cap_error(err: Any = "", **_kw):
            capture["errored"] = True
            capture["error"] = str(err)

        async def cap_status(*_a, **_kw):
            pass  # swallow intermediate routing/complete statuses

        async def cap_agent_reply(data: Any = None, *_a, **_kw):
            if isinstance(data, dict):
                _append(data.get("text") or data.get("content"))

        async def cap_interactive(data: Any = None, *_a, **_kw):
            capture["interactive"] = data  # swallow but remember

        callbacks.on_response = cap_response
        callbacks.on_error = cap_error
        callbacks.on_status = cap_status
        if orig["on_agent_reply"] is not None:
            callbacks.on_agent_reply = cap_agent_reply
        if orig["on_interactive"] is not None:
            callbacks.on_interactive = cap_interactive

        # Suppress per-step history writes. `_tool_loop` finalizes each step's
        # text via `_finalize_response`, which would persist intermediate step
        # output as assistant messages and pollute the conversation. We want
        # history to read [user] -> [final synthesized answer], so no-op the
        # assistant save during the step; the brain saves only the final.
        sm = self.orch.session_manager
        orig_save = sm.save_message

        def _noop_save(*_a, **_k):
            return None

        sm.save_message = _noop_save

        prior_active = getattr(self.orch, "active_agent", None)
        try:
            agent = await sync_to_async(self.orch.supervisor.get_agent)(step.agent)
            if not agent:
                return self._failed(step, "agent not found")
            self.orch.active_agent = agent
            # Pass the REAL conversation state (history + focus) so the domain
            # agent can resolve pronouns / scope to focused entities, exactly as
            # it would under normal _route_to_agent. Falls back to empty only if
            # the brain didn't supply state.
            step_state = state if state is not None else {"messages": []}
            decision = await sync_to_async(agent.get_llm_decision)(step_query, step_state)
            await self.orch._tool_loop(decision, step.agent)
        except Exception as exc:
            logger.exception("[brain] step %d (%s) crashed", step.n, step.agent)
            capture["errored"] = True
            capture["error"] = str(exc)
        finally:
            self.orch.active_agent = prior_active
            sm.save_message = orig_save
            callbacks.on_response = orig["on_response"]
            callbacks.on_error = orig["on_error"]
            callbacks.on_status = orig["on_status"]
            if orig["on_agent_reply"] is not None:
                callbacks.on_agent_reply = orig["on_agent_reply"]
            if orig["on_interactive"] is not None:
                callbacks.on_interactive = orig["on_interactive"]

        raw = "\n".join(capture["parts"]).strip()
        success = bool(raw) and not capture["errored"]
        summary = await self._summarize(raw) if success else (raw or capture["error"])

        result = StepResult(
            n=step.n, kind=step.kind, agent=step.agent, tool=step.tool,
            success=success, output=raw, summary=summary,
        )
        if plan_event:
            await plan_event(
                {"type": "brain_step_done", "n": step.n, "success": success,
                 "summary": (result.summary or "")[:240]}
            )
        return result

    # -- parallel-safe fast gather ----------------------------------------
    async def run_gather_fast(
        self,
        step: BrainStep,
        query: str,
        results: List[StepResult],
        state: dict | None = None,
    ) -> StepResult:
        """Run a READ step without the shared-state tool loop, so many gather
        steps can run CONCURRENTLY.

        It resolves the agent, gets ONE tool decision, executes only read tools
        directly (writes are skipped — they must go through HITL), and captures
        raw output. It mutates no shared orchestrator state (no active_agent
        swap, no callback swap, no save_message patch), so it is safe under
        ``asyncio.gather``. Final redaction/synthesis still happens downstream.
        """
        step_query = self._build_step_query(step, query, results)
        step_state = state if state is not None else {"messages": []}
        try:
            agent = await sync_to_async(self.orch.supervisor.get_agent)(step.agent)
            if agent is None:
                return self._failed(step, "agent not found")
            # thread_sensitive=False → each concurrent gather runs in its OWN
            # thread, so the LLM decisions actually overlap (the default shares a
            # single thread and would serialize them).
            decision = await sync_to_async(agent.get_llm_decision, thread_sensitive=False)(
                step_query, step_state
            )
        except Exception as exc:
            logger.exception("[brain] fast-gather step %d (%s) decision crashed",
                             step.n, step.agent)
            return self._failed(step, str(exc))

        parts: List[str] = []
        for tc in (decision.get("tool_calls") or []):
            name = tc.get("name")
            args = dict(tc.get("args") or {})
            if not name:
                continue
            # NEVER auto-run a write tool in a parallel gather — it must surface
            # an HITL card, which this path can't do. Skip it; the planner
            # should have typed it as `execute` anyway.
            try:
                if self.orch.hitl_manager.needs_approval(name, args):
                    logger.debug("[brain] fast-gather skipping write tool %s", name)
                    continue
            except Exception:
                pass
            out = await self._exec_read_tool(agent, name, args)
            if out:
                parts.append(out)

        if not parts:
            msg = decision.get("ai_message")
            if msg is not None:
                parts.append(coerce_to_text(getattr(msg, "content", msg)))

        raw = "\n".join(p for p in parts if p).strip()
        success = bool(raw)
        summary = await self._summarize(raw) if success else (raw or "(no result)")
        return StepResult(
            n=step.n, kind=step.kind, agent=step.agent, tool=step.tool,
            success=success, output=raw, summary=summary,
        )

    async def _exec_read_tool(self, agent, name: str, args: dict) -> str:
        """Resolve and run a single read tool with correct user scoping."""
        tool = None
        try:
            tool = agent.get_tool_by_name(name)
        except Exception:
            tool = None
        if tool is None:
            try:
                from ai_agents.tools.shared_registry import get_shared_tool
                tool = get_shared_tool(name)
            except Exception:
                tool = None
        if tool is None:
            return ""
        # Mirror the orchestrator's per-user default scoping for badge reads.
        if name in {"get_badges", "get_badge_count"} and self.orch.user and not args.get("user_id"):
            args = {**args, "user_id": self.orch.user.id}
        scope_token = set_acting_user(self.orch.user)
        try:
            res = await asyncio.wait_for(
                sync_to_async(tool._run, thread_sensitive=False)(**args),
                timeout=_GATHER_TOOL_TIMEOUT,
            )
        except asyncio.TimeoutError:
            res = {"error": f"tool {name} timed out"}
        except Exception as exc:
            res = {"error": f"tool {name} failed: {exc}"}
        finally:
            reset_acting_user(scope_token)
        return self._stringify(res)

    @staticmethod
    def _stringify(res: Any) -> str:
        if res is None:
            return ""
        if isinstance(res, str):
            return res
        try:
            return json.dumps(res, default=str, ensure_ascii=False)
        except Exception:
            return str(res)

    # -- conditional evaluation -------------------------------------------
    async def evaluate_condition(
        self,
        step: BrainStep,
        query: str,
        results: List[StepResult],
        state: dict | None = None,
    ) -> tuple[bool, str, StepResult]:
        """Read the evidence for a condition and judge it true/false.

        Returns ``(met, reason, StepResult)``. The brain uses ``met`` to decide
        whether the dependent action steps run or get pruned.
        """
        # Reuse the fast read path to collect the evidence for the condition.
        gathered = await self.run_gather_fast(step, query, results, state)
        evidence = (gathered.output or gathered.summary or "").strip() or "(no data found)"

        prompt = (
            "Evaluate whether a condition is TRUE based only on the evidence.\n\n"
            f"Condition: {step.intent}\n\n"
            f"Evidence:\n{evidence}\n\n"
            'Respond with strict JSON: {"met": true|false, "reason": "one short sentence"}.'
        )
        met, reason = False, "could not evaluate the condition"
        try:
            llm = get_llm(fast=True, temperature=0.0, max_tokens=200)
            resp = await sync_to_async(
                lambda: invoke_with_trace(
                    llm,
                    prompt,
                    operation_name="brain_evaluate_condition",
                    agent_name="brain_executor",
                    phase="llm",
                    fast=True,
                )
            )()
            text = coerce_to_text(resp.content if hasattr(resp, "content") else resp)
            data = self._parse_json_obj(text)
            met = bool(data.get("met", False))
            reason = str(data.get("reason") or reason)
        except Exception as exc:
            logger.warning("[brain] condition eval failed: %s", exc)

        result = StepResult(
            n=step.n, kind="conditional", agent=step.agent, tool=step.tool,
            success=met, output=evidence,
            summary=f"Condition {'met' if met else 'not met'}: {reason}",
        )
        return met, reason, result

    @staticmethod
    def _parse_json_obj(text: str) -> dict:
        text = (text or "").strip()
        start, end = text.find("{"), text.rfind("}")
        if start != -1 and end != -1 and end > start:
            try:
                return json.loads(text[start:end + 1])
            except Exception:
                pass
        low = text.lower()
        return {"met": ("true" in low and "false" not in low[:low.find("true")] if "true" in low else False)}

    # -- synthesis --------------------------------------------------------
    async def synthesize(self, query: str, plan: BrainPlan, results: List[StepResult]) -> str:
        """Compose ONE coherent, user-facing answer from all step outputs."""
        if not results:
            return "I wasn't able to complete that."

        # Single successful NON-gather step (execute/delegate already produced
        # user-facing prose): return verbatim — no extra LLM. Gather steps now
        # return RAW tool output (JSON), so they must always be synthesized into
        # readable prose below.
        successful = [r for r in results if r.success]
        if len(results) == 1 and successful and successful[0].kind != "gather":
            return successful[0].output or successful[0].summary

        blocks = []
        for r in results:
            tag = r.agent if r.success else f"{r.agent} (failed)"
            blocks.append(f"[{r.n} · {tag}] {r.summary or r.output or '(no output)'}")
        joined = "\n".join(blocks)

        prompt = (
            "You are Bravo. Compose ONE concise, direct reply to the user's request "
            "using the step results below. Speak as the assistant that did the work "
            "(\"I found…\", \"I created…\"). Do not mention steps, agents, or tools. "
            "If something failed, say so plainly.\n\n"
            "Format for readability with Markdown: when you list more than ~3 items "
            "(projects, tasks, clients, etc.) use a bulleted list (one item per "
            "line), and **bold** key names or counts. Use a short lead-in sentence "
            "before a list. Keep prose tight — no walls of comma-separated text.\n\n"
            "After the prose, append a fenced block of 2-4 next-step suggestion "
            "chips the user is likely to want next, EXACTLY in this form:\n"
            "```bravo_reply\n"
            '{"chips": [{"id": "short-key", "label": "2-5 words", "prompt": "the message sent when tapped"}]}\n'
            "```\n"
            "Chip labels are 2-5 words; prompts are full natural-language follow-ups. "
            "Omit the block entirely if no useful follow-up exists.\n\n"
            f"User request: {query}\n\n"
            f"Step results:\n{joined}"
        )
        try:
            # The final answer is what the user actually reads — use the
            # stronger model with room to reason (cost is not the constraint;
            # answer quality is). Parallel gathering already bought back the time.
            llm = get_llm(fast=False, temperature=0.2, max_tokens=1500)
            resp = await sync_to_async(
                lambda: invoke_with_trace(
                    llm,
                    prompt,
                    operation_name="brain_synthesize",
                    agent_name="brain_executor",
                    phase="llm",
                    fast=False,
                )
            )()

            text = coerce_to_text(resp.content if hasattr(resp, "content") else resp)
            return (text or "").strip() or joined
        except Exception as exc:
            logger.warning("[brain] synthesis failed, falling back to join: %s", exc)
            return joined

    # -- helpers ----------------------------------------------------------
    def _build_step_query(self, step: BrainStep, query: str, results: List[StepResult]) -> str:
        lines = [step.intent, "", f"(Original request: {query})"]
        if step.tool:
            lines.append(f"(Preferred tool: {step.tool})")
        deps = [r for r in results if r.n in step.depends_on and r.success]
        if deps:
            lines.append("\nContext from earlier steps:")
            for r in deps:
                lines.append(f"- {r.summary or r.output}")
        return "\n".join(lines)

    @staticmethod
    async def _summarize(raw: str) -> str:
        if len(raw) < 400:
            return raw
        try:
            return await sync_to_async(summarize_for_context)(raw)
        except Exception:
            return raw[:600]

    @staticmethod
    def _failed(step: BrainStep, reason: str) -> StepResult:
        return StepResult(
            n=step.n, kind=step.kind, agent=step.agent, tool=step.tool,
            success=False, output="", summary=reason,
        )
